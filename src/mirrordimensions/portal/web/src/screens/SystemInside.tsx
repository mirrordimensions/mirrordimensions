// SPDX-License-Identifier: Apache-2.0
// A system simulated from a description, from the inside: the groups of records it keeps,
// the operations that answer by shape only, and for one operation what a request must
// carry and what the agent gets back. Two things bring it closer to the real system:
// keeping the description's examples, and saying what an operation does.

import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { PortalError, send, useApi } from "../api";
import { ANSWER_WORDS, LIMIT_WORDS, SHOW_WORDS, type Show, leftByGroup, matches, nest, parseJson, roleWords } from "../inside";
import { PendingChanges } from "../pending";
import type {
  Change,
  ExamplesReview,
  Inside,
  InsideGroup,
  InsideOperation,
  InsideOperationDetail,
  RunSummary,
  Rule,
  SystemDetail,
  UsedInRun,
} from "../types";
import { ErrorBox, Loading, PageHead, capitalize } from "../ui";
import { RuleEditor, TryPanel } from "./System";

const LISTED = 150; // operations shown at once; a search narrows the rest
const FIELDS = 14; // fields of a request shown before "show every field"

type Chosen = { kind: "records" | "path"; name: string } | undefined;

export function SystemInside(props: { appId: string; system: SystemDetail; agents: string[]; tick: number; onEdited: () => void }) {
  const { appId, system, tick, onEdited } = props;
  const inside = useApi<Inside>(`/systems/${appId}/inside?t=${tick}`);
  const runs = useApi<RunSummary[]>("/runs");
  const [show, setShow] = useState<Show>("all");
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState<Chosen>();
  const [chosen, setChosen] = useState<string>();
  const [run, setRun] = useState("");
  const used = useApi<UsedInRun>(run ? `/systems/${appId}/used/${run}` : null);
  const d = inside.data;
  const usedOps = run ? used.data?.operations : undefined;
  const left = useMemo(() => (d ? leftByGroup(d, show, query, usedOps) : new Map<string, number>()), [d, show, query, usedOps]);
  const listed = useMemo(() => {
    if (!d) return [];
    return d.operations.filter(
      (o) => matches(o, show, query, usedOps) && (!group || (o.group === group.name && o.keeps === (group.kind === "records"))),
    );
  }, [d, show, query, usedOps, group]);
  const label = capitalize(appId.replace(/-/g, " "));
  const rulesByName = useMemo(() => new Map(system.rules.map((r) => [r.name, r])), [system.rules]);
  const surface = system.surfaces.find((s) => s.id === chosen);
  const pick = (kind: "records" | "path", name: string) => {
    setGroup(group?.kind === kind && group.name === name ? undefined : { kind, name });
  };

  return (
    <>
      <PageHead
        eyebrow={
          <>
            <Link to="/environment">Environment</Link> / Simulated from a description
          </>
        }
        title={label}
        sub={
          d ? (
            <>
              What is inside this system, as the world built it from <code>{d.spec}</code>. It is a stand-in: it keeps records and answers
              in declared shapes, and has no behaviour beyond that. Every result labels it as simulated.
            </>
          ) : undefined
        }
      >
        <span className="pill">Simulated</span>
      </PageHead>
      <ErrorBox error={inside.error ?? used.error} />
      <PendingChanges tick={tick} onApplied={onEdited} />
      {!d && !inside.error && <Loading what="the system" />}
      {d && (
        <>
          <div className="stats" aria-label="What the description holds">
            <span className="stat">
              Operations <b>{d.counts.operations}</b>
            </span>
            <span className="stat">
              Groups of records <b>{d.counts.groups}</b>
            </span>
            <span className="stat">
              Answer by shape only <b>{d.counts.shape_only}</b>
            </span>
            <span className="stat">
              Check the request <b>{d.counts.checks}</b>
            </span>
            <span className="stat">
              Answer with an empty body <b>{d.counts.empty}</b>
            </span>
          </div>
          <Closer
            appId={appId}
            inside={d}
            runs={runs.data ?? []}
            run={run}
            used={run ? used.data : undefined}
            onRun={(id) => {
              setRun(id);
              setShow(id ? "used" : "all");
              setGroup(undefined);
            }}
            onToldOnly={() => setShow("behaviour")}
            onEdited={onEdited}
          />
          <div className="toolbar inside-find">
            <label className="field" style={{ flex: "1 1 260px" }}>
              Find a path, a group or an operation
              <input type="search" value={query} placeholder="tickets, status, POST" onChange={(e) => setQuery(e.target.value)} />
            </label>
            <div className="toolbar" role="group" aria-label="Show">
              {SHOW_WORDS.map(([value, words]) => (
                <button key={value} type="button" className="small" aria-pressed={show === value} onClick={() => setShow(value)}>
                  {words}
                </button>
              ))}
              {run && (
                <button type="button" className="small" aria-pressed={show === "used"} onClick={() => setShow("used")}>
                  Used in the run
                </button>
              )}
            </div>
          </div>
          <div className="grid">
            <div className="wide inside-main">
              <section className="card flush" aria-labelledby="records-title">
                <div className="card-head inside-head">
                  <h2 id="records-title">Keeps records</h2>
                  <p className="note">
                    A path that lists or creates, with a path for one record beside it. What an agent creates here can be read back, changed
                    and deleted. A group drawn inside another belongs to each of its records.
                  </p>
                </div>
                {d.groups.length ? (
                  <ul className="inside-boxes">
                    {nest(d.groups).map(({ group: g, inside: within }) => (
                      <li key={g.name}>
                        <GroupBox g={g} left={left.get(`records:${g.name}`) ?? 0} chosen={group} onPick={pick} />
                        {within.length > 0 && (
                          <ul className="inside-nested" aria-label={`Inside each of ${g.name}`}>
                            {within.map((w) => (
                              <li key={w.name}>
                                <GroupBox g={w} left={left.get(`records:${w.name}`) ?? 0} chosen={group} onPick={pick} within={g.name} />
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="muted inside-none">The description holds no path that lists or creates beside a path for one record.</p>
                )}
              </section>
              <section className="card flush" aria-labelledby="shape-title">
                <div className="card-head inside-head">
                  <h2 id="shape-title">Answers by shape only</h2>
                  <p className="note">
                    Every other operation, grouped by the start of its path. A request is checked where the description says what it must
                    carry. The answer is a value of the declared shape, or an empty body where none is declared. Nothing is kept and nothing
                    is computed.
                  </p>
                </div>
                {d.paths.length ? (
                  <ul className="inside-boxes">
                    {d.paths.map((p) => {
                      const n = left.get(`path:${p.prefix}`) ?? 0;
                      const on = group?.kind === "path" && group.name === p.prefix;
                      return (
                        <li key={p.prefix}>
                          <button type="button" className={`inside-box path ${n ? "" : "none"}`} aria-pressed={on} onClick={() => pick("path", p.prefix)}>
                            <span className="name mono">{p.prefix}</span>
                            <span className="meta">
                              {n === p.operations ? `${p.operations} operation${p.operations === 1 ? "" : "s"}` : `${n} of ${p.operations} shown`}
                            </span>
                            <span className="meta">
                              Request checked on {p.checks} · empty answer on {p.empty}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="muted inside-none">Every operation in the description acts on a group of records.</p>
                )}
              </section>
              <section className="card flush" aria-labelledby="ops-title">
                <div className="card-head">
                  <h2 id="ops-title" style={{ margin: 0 }}>
                    {group ? `Operations in ${group.name}` : "Operations"}
                  </h2>
                  <span className="note" role="status">
                    {listed.length} of {d.counts.operations}
                    {listed.length > LISTED ? `, the first ${LISTED} shown` : ""}
                  </span>
                  <span style={{ flex: 1 }} />
                  {group && (
                    <button type="button" className="small" onClick={() => setGroup(undefined)}>
                      Show every group
                    </button>
                  )}
                </div>
                <div className="table-wrap" tabIndex={0}>
                  <table className="surfaces">
                    <thead>
                      <tr>
                        <th scope="col">Operation</th>
                        <th scope="col">Part</th>
                        <th scope="col">Gives back</th>
                        {usedOps && <th scope="col">In the run</th>}
                      </tr>
                    </thead>
                    <tbody>
                      {listed.slice(0, LISTED).map((o) => (
                        <OperationRow key={o.id} o={o} chosen={chosen === o.id} used={usedOps} onChoose={() => setChosen(o.id)} />
                      ))}
                      {listed.length === 0 && (
                        <tr>
                          <td colSpan={usedOps ? 4 : 3} className="muted">
                            {show === "used" && used.data && used.data.requests === 0
                              ? "That run made no request to this system."
                              : "No operation matches. Clear the search or show everything."}
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
            <aside className="narrow live-side inside-side" aria-label="Selected operation">
              {chosen ? (
                <OperationPanel key={chosen} appId={appId} opId={chosen} tick={tick} onEdited={onEdited} />
              ) : (
                <section className="card">
                  <h2>Selected operation</h2>
                  <p className="muted">
                    Choose a group to list its operations, then an operation to see what a request must carry, what the agent gets back, and
                    to say what it does.
                  </p>
                </section>
              )}
              {surface && <TryPanel key={`try-${surface.id}`} appId={appId} surface={surface} />}
              {surface && (
                <details className="card inside-rule">
                  <summary>Slow it down or make it fail</summary>
                  <RuleEditor
                    key={surface.id}
                    appId={appId}
                    surface={surface}
                    existing={surface.customized_by.map((n) => rulesByName.get(n)).find((r): r is Rule => Boolean(r))}
                    errors={system.errors}
                    agents={props.agents}
                    onSaved={onEdited}
                  />
                </details>
              )}
            </aside>
          </div>
        </>
      )}
    </>
  );
}

function GroupBox(props: { g: InsideGroup; left: number; chosen: Chosen; onPick: (kind: "records", name: string) => void; within?: string }) {
  const { g, left } = props;
  const on = props.chosen?.kind === "records" && props.chosen.name === g.name;
  return (
    <button type="button" className={`inside-box ${props.within ? "nested" : ""} ${left ? "" : "none"}`} aria-pressed={on} onClick={() => props.onPick("records", g.name)}>
      <span className="name">{g.name}</span>
      <span className="meta">
        {left === g.operations ? `${g.operations} operation${g.operations === 1 ? "" : "s"}` : `${left} of ${g.operations} shown`} · {g.records}{" "}
        record{g.records === 1 ? "" : "s"} to start
      </span>
      <span className="host">{g.path}</span>
      <span className="meta mono">{g.methods.join(" ")}</span>
      {g.refers.map((r) => (
        <span key={r.field} className="meta refers">
          <span className="mono">{r.field}</span> names one of {r.group}
        </span>
      ))}
    </button>
  );
}

function OperationRow(props: { o: InsideOperation; chosen: boolean; used: Record<string, number> | undefined; onChoose: () => void }) {
  const { o } = props;
  return (
    <tr className={props.chosen ? "selected" : ""}>
      <th scope="row">
        <button type="button" className="link" aria-pressed={props.chosen} onClick={props.onChoose}>
          <span className="mono">
            {o.method} {o.path}
          </span>
        </button>
        <div className="inside-tags">
          {o.checks && <span className="tag">Request checked</span>}
          {o.behaviour && <span className="tag good">Told what to do</span>}
          {o.limit && <span className="tag bad">{o.limit === "upload" ? "Upload: not done" : "Stream: not done"}</span>}
        </div>
      </th>
      <td>{roleWords(o)}</td>
      <td>{o.answer === "empty" ? <span className="tag bad">Empty body</span> : ANSWER_WORDS[o.answer]}</td>
      {props.used && <td>{props.used[o.id] ? `${props.used[o.id]} request${props.used[o.id] === 1 ? "" : "s"}` : "Not used"}</td>}
    </tr>
  );
}

/** The two things that bring a stand-in closer to the system it stands for. */
function Closer(props: {
  appId: string;
  inside: Inside;
  runs: RunSummary[];
  run: string;
  used: UsedInRun | undefined;
  onRun: (id: string) => void;
  onToldOnly: () => void;
  onEdited: () => void;
}) {
  const { inside, runs } = props;
  const [review, setReview] = useState<ExamplesReview>();
  const [source, setSource] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<PortalError>();
  const ask = (write: boolean) => {
    setBusy(true);
    setError(undefined);
    send<ExamplesReview>("POST", `/systems/${props.appId}/examples`, { source, write })
      .then((r) => {
        setReview(r);
        if (write) props.onEdited();
      })
      .catch((err: unknown) => err instanceof PortalError && setError(err))
      .finally(() => setBusy(false));
  };
  return (
    <section className="card flush inside-closer" aria-labelledby="closer-title">
      <div className="card-head inside-head">
        <h2 id="closer-title">Bring it closer to the real system</h2>
        <p className="note">
          A description gives shapes, not behaviour. Two things narrow the gap. Neither makes it the real product, and results still label it
          as simulated.
        </p>
      </div>
      <div className="inside-two">
        <div>
          <h3>
            1. Keep the description&rsquo;s examples{" "}
            <span className={`tag ${inside.counts.examples ? "good" : "bad"}`}>
              {inside.counts.examples ? `${inside.counts.examples} kept` : "None kept"}
            </span>
          </h3>
          <p className="note">
            {inside.counts.examples
              ? "Where the description gives an example for an answer, the operation answers with it. Elsewhere the answer is made up from field types."
              : "This world's copy holds shapes only, so answers are made up from field types. With the examples kept, an operation answers with the example its description gives."}{" "}
            Examples can hold real names, addresses and keys, and what is kept reaches the agent and its model provider, so you review them
            first.
          </p>
          <details className="inside-source">
            <summary>Read them from another file</summary>
            <label className="field">
              A file on this computer, or an https address
              <input type="text" value={source} placeholder="~/apis/helpdesk.yaml" onChange={(e) => setSource(e.target.value)} />
            </label>
            <p className="note">Left empty, the file this system was imported from is read again.</p>
          </details>
          <div className="toolbar">
            <button type="button" className={review ? "" : "primary"} disabled={busy} onClick={() => ask(false)}>
              {busy && !review ? "Reading…" : "Review its examples"}
            </button>
          </div>
          <ErrorBox error={error} />
          {review && !review.spec && (
            <div className="detail-pane" role="status">
              <p>
                <b>{review.kept}</b> example{review.kept === 1 ? "" : "s"} would be kept and <b>{review.left_out}</b> left out, read from{" "}
                <span className="mono">{review.source}</span>.
                {review.operations !== review.operations_now &&
                  ` That file describes ${review.operations} operations; the world's copy has ${review.operations_now}.`}
              </p>
              {review.shown_left_out.length > 0 && (
                <details open>
                  <summary>Left out ({review.left_out})</summary>
                  <ul className="inside-examples">
                    {review.shown_left_out.map((e, i) => (
                      <li key={`${e.where}-${i}`}>
                        <span className="mono">{e.where}</span>
                        <span className="note">{e.left_out}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
              {review.shown_kept.length > 0 && (
                <details>
                  <summary>
                    Would be kept ({review.kept}
                    {review.kept > review.shown_kept.length ? `, the first ${review.shown_kept.length} shown` : ""})
                  </summary>
                  <ul className="inside-examples">
                    {review.shown_kept.map((e, i) => (
                      <li key={`${e.where}-${i}`}>
                        <span className="mono">{e.where}</span>
                        <code>{e.value}</code>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
              <div className="toolbar">
                <button type="button" className="primary" disabled={busy || review.kept === 0} onClick={() => ask(true)}>
                  Keep {review.kept} example{review.kept === 1 ? "" : "s"}
                </button>
                <button type="button" onClick={() => setReview(undefined)}>
                  Keep none
                </button>
              </div>
              <p className="note">
                Keeping them writes a new file beside the world&rsquo;s copy and points this system at it. It needs a rebuild.
              </p>
            </div>
          )}
          {review?.spec && (
            <p role="status" className="note">
              {review.kept} example{review.kept === 1 ? "" : "s"} kept in <span className="mono">{review.spec}</span>. It takes effect when
              the world is rebuilt.
            </p>
          )}
        </div>
        <div>
          <h3>
            2. Say what the operations your agent uses should do{" "}
            <span className={`tag ${inside.counts.behaviours ? "good" : "bad"}`}>
              {inside.counts.behaviours ? `${inside.counts.behaviours} told what to do` : "None told what to do"}
            </span>
          </h3>
          <p className="note">
            For an operation on a record: the fields it sets, and which changes of a field are allowed. For an operation that answers by
            shape only: the answer it gives. Start with the operations a run touched, not all {inside.counts.operations}.
          </p>
          <div className="toolbar">
            <label className="field">
              Show what a run used
              <select value={props.run} onChange={(e) => props.onRun(e.target.value)}>
                <option value="">No run chosen</option>
                {runs.slice(0, 50).map((r) => (
                  <option key={r.run_id} value={r.run_id}>
                    {r.run_id} · {r.scenario ?? "no scenario"} · {r.agent ?? "no agent"}
                  </option>
                ))}
              </select>
            </label>
            {(inside.counts.behaviours ?? 0) > 0 && (
              <button type="button" onClick={props.onToldOnly}>
                Show those told what to do
              </button>
            )}
          </div>
          {props.run && props.used && (
            <p role="status" className="note">
              That run made {props.used.requests} request{props.used.requests === 1 ? "" : "s"} to this system, to{" "}
              {Object.keys(props.used.operations).length} operation{Object.keys(props.used.operations).length === 1 ? "" : "s"}. The list
              below shows them.
            </p>
          )}
          <p className="note">Choose an operation below to say what it does.</p>
        </div>
      </div>
    </section>
  );
}

function OperationPanel(props: { appId: string; opId: string; tick: number; onEdited: () => void }) {
  const { appId, opId } = props;
  // Asked again in place when something is saved, so the note about the save stays.
  const op = useApi<InsideOperationDetail>(`/systems/${appId}/operations/${encodeURIComponent(opId)}?t=${props.tick}`);
  const [every, setEvery] = useState(false);
  const d = op.data;
  if (!d) {
    return (
      <section className="card">
        <h2>Selected operation</h2>
        <ErrorBox error={op.error} />
        {!op.error && <Loading what="the operation" />}
      </section>
    );
  }
  const fields = every ? d.fields : d.fields.slice(0, FIELDS);
  return (
    <section className="card inside-op" aria-labelledby="op-title">
      <p className="eyebrow">Selected · {d.group}</p>
      <h2 id="op-title" className="mono">
        <span className="method">{d.method}</span> {d.path}
      </h2>
      {d.sentence && d.sentence !== `${d.method} ${d.path}` && <p className="note">{d.sentence}</p>}
      <div className="inside-tags">
        <span className="tag">{d.keeps ? "Keeps records" : "Shape only"}</span>
        <span className="tag">{d.checks ? "Request checked" : "Any request accepted"}</span>
        {d.answer === "empty" && <span className="tag bad">No answer declared</span>}
        {d.answer === "fixed" && <span className="tag good">Answer given by you</span>}
      </div>
      {d.limit && (
        <p className="notice" role="note">
          {LIMIT_WORDS[d.limit]}
        </p>
      )}
      <h3>What a request must carry</h3>
      {d.fields.length ? (
        <>
          <div className="table-wrap" tabIndex={0}>
            <table className="inside-fields">
              <thead>
                <tr>
                  <th scope="col">Field</th>
                  <th scope="col">Kind</th>
                  <th scope="col">Rule</th>
                </tr>
              </thead>
              <tbody>
                {fields.map((f, i) => (
                  <tr key={`${f.name}-${i}`}>
                    <th scope="row" className="mono" style={{ paddingLeft: 8 + f.depth * 16 }}>
                      {f.name}
                    </th>
                    <td>{f.kind}</td>
                    <td>{[f.required ? "Required" : "", f.rule].filter(Boolean).join(" · ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {d.fields.length > FIELDS && (
            <button type="button" className="link" onClick={() => setEvery(!every)}>
              {every ? "Show fewer fields" : `Show every field (${d.fields.length})`}
            </button>
          )}
          <p className="note">A request that does not fit is refused with {d.refuses_with} and the reason.</p>
        </>
      ) : (
        <p className="note">
          {d.checks
            ? "A JSON body, of any fields."
            : ["POST", "PUT", "PATCH"].includes(d.method)
              ? "The description declares no shape for the request, so any body is accepted."
              : "No body."}
        </p>
      )}
      {d.query.length > 0 && (
        <p className="note">
          In the address: <span className="mono">{d.query.join(", ")}</span>
        </p>
      )}
      <h3>What the agent gets back</h3>
      {d.answer === "empty" ? (
        <p className="inside-empty">
          <b>{d.status}, with an empty body.</b> The description declares no shape for this answer, and nothing runs behind it. Give it an
          answer below, or keep the description&rsquo;s examples if it has one for this operation.
        </p>
      ) : (
        <>
          <p className="note">
            <b>{d.status}.</b>{" "}
            {d.answer === "fixed"
              ? "The answer you gave it, every time."
              : d.answer === "record"
                ? "The record, as the service keeps it. One looks like this:"
                : d.answer === "list"
                  ? "The records it keeps, paged and filtered as the description says. One looks like this:"
                  : d.has_example
                    ? "Made from the examples its description gives, the same every time."
                    : "A value made up from the declared field types, the same every time."}
          </p>
          {d.sample && <pre className="inside-sample">{d.sample}</pre>}
        </>
      )}
      <Behaviour appId={appId} d={d} onEdited={props.onEdited} />
    </section>
  );
}

const ON_A_RECORD = ["create", "replace", "update", "action"];

function Behaviour(props: { appId: string; d: InsideOperationDetail; onEdited: () => void }) {
  const { appId, d } = props;
  const now = d.behaviour;
  const told = now.answer !== null || Object.keys(now.set).length > 0 || Object.keys(now.transitions).length > 0;
  const [answer, setAnswer] = useState(now.answer ?? (d.answer === "shape" ? d.sample : ""));
  const [status, setStatus] = useState(String(now.status ?? d.status));
  const [fields, setFields] = useState(Object.keys(now.set).length ? JSON.stringify(now.set, null, 2) : "");
  const [moves, setMoves] = useState(Object.keys(now.transitions).length ? JSON.stringify(now.transitions, null, 2) : "");
  const [problem, setProblem] = useState("");
  const [error, setError] = useState<PortalError>();
  const [saved, setSaved] = useState<Change>();
  const url = `/systems/${appId}/operations/${encodeURIComponent(d.id)}/behaviour`;
  const done = (c: Change) => {
    setSaved(c);
    props.onEdited();
  };
  const fail = (err: unknown) => err instanceof PortalError && setError(err);
  /** What was typed, as the body to save; or the reason it cannot be saved. */
  const typed = (): { body?: Record<string, unknown>; problem?: string } => {
    if (d.keeps) {
      const set = parseJson(fields);
      const transitions = parseJson(moves);
      const bad = set.problem ?? transitions.problem;
      return bad ? { problem: bad } : { body: { set: set.value ?? {}, transitions: transitions.value ?? {} } };
    }
    const given = parseJson(answer);
    if (given.problem) return { problem: given.problem };
    if (given.value === undefined) return { problem: "Give the answer as JSON." };
    const code = Number(status);
    if (!Number.isInteger(code) || code < 200 || code > 599) return { problem: "A status is a number from 200 to 599." };
    return { body: { answer: given.value, status: code } };
  };
  const save = () => {
    setError(undefined);
    const { body, problem: bad } = typed();
    setProblem(bad ?? "");
    if (body) send<Change>("PUT", url, body).then(done).catch(fail);
  };
  const remove = () => {
    setError(undefined);
    send<Change>("DELETE", url)
      .then((c) => {
        setAnswer(d.answer === "shape" ? d.sample : "");
        setStatus(String(d.status));
        setFields("");
        setMoves("");
        done(c);
      })
      .catch(fail);
  };
  if (d.keeps && !ON_A_RECORD.includes(d.role)) {
    return (
      <>
        <h3>What it does beyond its shape</h3>
        <p className="note">Reading, listing and deleting records need nothing said: the service keeps the records and answers from them.</p>
      </>
    );
  }
  return (
    <div className="inside-behaviour">
      <h3>{d.keeps ? "What it does to the record" : "Give it an answer"}</h3>
      {d.keeps ? (
        <>
          <label className="field">
            Fields it sets, as JSON
            <textarea rows={3} value={fields} placeholder={'{"status": "closed"}'} onChange={(e) => setFields(e.target.value)} />
            <span className="note">Without this, an action such as close returns the record unchanged.</span>
          </label>
          <label className="field">
            Changes of a field it allows, as JSON
            <textarea
              rows={4}
              value={moves}
              placeholder={'{"status": {"open": ["pending", "closed"], "closed": []}}'}
              onChange={(e) => setMoves(e.target.value)}
            />
            <span className="note">For a field, the values each value may change to. Any other change is refused with a conflict.</span>
          </label>
        </>
      ) : (
        <>
          <label className="field">
            The body it answers with, as JSON
            <textarea rows={8} value={answer} placeholder={'{"ok": true}'} onChange={(e) => setAnswer(e.target.value)} />
            <span className="note">
              The same answer every time, whatever the request. Use test data: it reaches the agent and its model provider.
            </span>
          </label>
          <label className="field">
            Status
            <input type="text" inputMode="numeric" value={status} onChange={(e) => setStatus(e.target.value)} />
          </label>
        </>
      )}
      {problem && (
        <div className="error" role="alert">
          <p>{problem}</p>
        </div>
      )}
      <ErrorBox error={error} />
      <div className="toolbar">
        <button type="button" className="primary" onClick={save}>
          {told ? "Save the change" : d.keeps ? "Save what it does" : "Save the answer"}
        </button>
        {told && (
          <button type="button" onClick={remove}>
            Take it away
          </button>
        )}
      </div>
      {saved && (
        <p role="status" className="note">
          Saved to mirror.yaml. It takes effect when the world is rebuilt.
        </p>
      )}
    </div>
  );
}
