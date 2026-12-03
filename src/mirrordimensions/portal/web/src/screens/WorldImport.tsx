// SPDX-License-Identifier: Apache-2.0
// World import (decision 0025): choose files on this computer, then review what they
// described, settle where they disagree, and apply it. The same draft as
// `mirror world import`: either can be used, and each sees what the other did. For a world
// the wizard is defining, applying returns to the wizard with the imported systems.

import { Fragment, useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { PortalError, get, send, useApi } from "../api";
import type { BuildJob, FolderList, ImportApplied, ImportConflict, ImportFinding, ImportReview, WorldEntry } from "../types";
import { ErrorBox, Loading, PageHead } from "../ui";
import { WorldTabs } from "./Worlds";

export function WorldImport() {
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const folder = search.get("folder") ?? "";
  const query = folder ? `?folder=${encodeURIComponent(folder)}` : "";
  const loaded = useApi<ImportReview | null>(`/world/import${query}`);
  const kinds = useApi<{ name: string; label: string }[]>("/world/import/kinds");
  const [review, setReview] = useState<ImportReview | null>();
  const [error, setError] = useState<PortalError>();
  const places = useApi<{ label: string; path: string }[]>("/world/import/places");
  const [paths, setPaths] = useState("");
  const [kind, setKind] = useState("");
  const [how, setHow] = useState<"found" | "browse" | "upload" | "paste" | "type">("found");
  const [picked, setPicked] = useState<string[]>([]);
  const [pasted, setPasted] = useState("");
  const [pasteName, setPasteName] = useState("");
  const [busy, setBusy] = useState(false);
  const [applied, setApplied] = useState<ImportApplied>();
  const [problems, setProblems] = useState<ImportReview["problems"]>([]);
  const [note, setNote] = useState("");
  const worlds = useApi<WorldEntry[]>("/worlds");
  // Another world's import is another review: what was shown belongs to the last one.
  useEffect(() => {
    setReview(undefined);
    setApplied(undefined);
    setProblems([]);
  }, [folder]);

  const shown = review !== undefined ? review : loaded.data;
  const fail = (err: unknown) => err instanceof PortalError && setError(err);
  const act = <T,>(call: Promise<T>, then: (value: T) => void) => {
    setError(undefined);
    setBusy(true);
    call
      .then(then)
      .catch(fail)
      .finally(() => setBusy(false));
  };
  const target = folder ? { folder } : {};
  const decide = (subject: string, decision: string) =>
    act(send<ImportReview>("PATCH", `/world/import/findings/${encodeURIComponent(subject)}`, { ...target, decision }), setReview);

  const wizard = `/worlds/new?folder=${encodeURIComponent(folder)}`;
  const entry = (worlds.data ?? []).find((w) => (folder ? w.folder === folder || w.name === folder : w.current));
  const defining = folder !== "" && (entry === undefined || entry.state === "draft");
  const page = (to: string) => {
    void navigate(to ? `/worlds/import?folder=${encodeURIComponent(to)}` : "/worlds/import");
  };
  /** The import goes to another world: with what was read so far, when something was. */
  const retarget = (to: string, fresh: boolean) => {
    if (shown)
      act(send<{ folder: string }>("POST", "/world/import/move", { ...target, to: to || null, new: fresh }), (moved) => {
        setNote("The files were read again for that world.");
        page(moved.folder);
      });
    else if (fresh) act(send<unknown>("POST", "/worlds/draft", { folder: to }), () => page(to));
    else page(to);
  };
  const toggle = (path: string) => setPicked(picked.includes(path) ? picked.filter((p) => p !== path) : [...picked, path]);
  const read = (list: string[]) =>
    act(send<ImportReview>("POST", "/world/import", { ...target, paths: list, kind: kind || null }), (r) => {
      // A review with nothing in it means no file was read: stay on the files, with why.
      setReview(r.sources.length > 0 ? r : review !== undefined ? review : (loaded.data ?? null));
      setProblems(r.problems);
      setNote("");
      setPaths("");
      setPicked([]);
    });
  /** Files chosen with the computer's own picker: each is read here and kept as pasted text is. */
  const upload = async (files: File[]) => {
    setError(undefined);
    setBusy(true);
    const failed: ImportReview["problems"] = [];
    const kept: string[] = [];
    let last: ImportReview | undefined;
    for (const file of files) {
      try {
        const r = await send<ImportReview>("POST", "/world/import/paste", {
          ...target,
          name: uploadName(file.name),
          text: await file.text(),
          kind: kind || null,
        });
        failed.push(...r.problems);
        if (r.problems.length === 0) {
          last = r;
          kept.push(r.pasted?.path ?? file.name);
        }
      } catch (err) {
        if (err instanceof PortalError) failed.push({ file: file.name, what: err.message, why: "", fix: "" });
      }
    }
    if (last) setReview(last);
    setProblems(failed);
    setNote(kept.length > 0 ? `Kept in this world as ${kept.join(", ")}, with anything that looks like a credential left out.` : "");
    setBusy(false);
  };
  const stage = applied ? 3 : shown ? 2 : 1;
  return (
    <>
      <PageHead
        eyebrow={
          <>
            <Link to="/worlds">Worlds</Link> / {defining ? <Link to={wizard}>New world</Link> : (entry?.name ?? "This world")} / Import
          </>
        }
        title={shown ? "Review what was understood" : "Import a description"}
        sub="Files are read where they are on this computer and never copied; text you paste is kept in this world's folder. Nothing is added to the world definition until you apply it."
      >
        {shown && !applied && (
          <div className="toolbar">
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                act(send<null>("DELETE", `/world/import${query}`), () => {
                  setReview(null);
                  setApplied(undefined);
                })
              }
            >
              Discard
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy || shown.open_conflicts > 0}
              onClick={() =>
                act(send<ImportApplied>("POST", "/world/import/apply", target), (result) => {
                  if (result.wizard) void navigate(wizard);
                  else setApplied(result);
                })
              }
            >
              Apply to the definition
            </button>
          </div>
        )}
      </PageHead>
      {!folder && <WorldTabs />}
      <ol className="stages-bar" aria-label="Where you are">
        {["Choose the files", "Review what was understood", defining ? "Back to the new world" : "Apply and build"].map((words, i) => (
          <li key={words} className={i + 1 === stage ? "now" : i + 1 < stage ? "done" : ""} aria-current={i + 1 === stage ? "step" : undefined}>
            <span className="num">0{i + 1}</span>
            {words}
          </li>
        ))}
      </ol>
      <ErrorBox error={error ?? loaded.error} />
      {problems.length > 0 && (
        <section className="notice" role="alert" aria-label="Files that could not be read">
          <p>
            <b>
              {problems.length === 1 ? "One file" : `${problems.length} files`} could not be read.
            </b>{" "}
            {shown ? "The others were." : "Nothing was read."}
          </p>
          <ul className="problem-list">
            {problems.map((f) => (
              <li key={f.file}>
                <span className="mono">{f.file}</span>
                <div>
                  {f.what} {f.why}
                </div>
                {f.fix && <div className="note">{f.fix}</div>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {note && (
        <p className="note" role="status">
          {note}
        </p>
      )}
      {loaded.loading && review === undefined && <Loading what="the import" />}
      {!applied && worlds.data && (
        <Target worlds={worlds.data} folder={folder} now={entry} busy={busy} moving={Boolean(shown)} onChoose={retarget} />
      )}
      {applied && <Applied applied={applied} other={folder ? (entry?.name ?? folder) : ""} folder={folder} />}
      {!loaded.loading && !applied && (
        <>
          <section className="card" aria-labelledby="read-title">
            <h2 id="read-title">{shown ? "Read more files" : "Which files describe the company?"}</h2>
            <p className="note">
              A list of the tools an agent connects to (such as .mcp.json), a tool list exported from an MCP server, an OpenAPI description
              of a service, Terraform state, or a CloudFormation template (for an AWS CDK app, a template from cdk.out). A description published on the web can be given by its address: it is fetched once and kept in this world&rsquo;s folder. Secret values are skipped and never stored; people&rsquo;s names and addresses are not
              read.
            </p>
            <div className="tabs wide-tabs" role="tablist" aria-label="Where the files are">
              {(
                [
                  ["found", "Found on this computer"],
                  ["browse", "Browse"],
                  ["upload", "Upload"],
                  ["paste", "Paste"],
                  ["type", "Type a path or address"],
                ] as const
              ).map(([value, words]) => (
                <button
                  key={value}
                  type="button"
                  role="tab"
                  aria-selected={how === value}
                  className={how === value ? "on" : ""}
                  onClick={() => {
                    setHow(value);
                    setPicked([]);
                  }}
                >
                  {words}
                </button>
              ))}
            </div>
            {how === "found" && (
              <div className="chooser">
                {(places.data ?? []).length === 0 ? (
                  <p className="note">
                    None of the usual places holds a tool list: this world&rsquo;s folder, your home folder, or an agent app&rsquo;s
                    settings. Browse for the file, or paste it.
                  </p>
                ) : (
                  <>
                    <p className="note">Found by name only. Nothing is opened until you choose it.</p>
                    <ul className="file-list">
                      {(places.data ?? []).map((f) => (
                        <li key={f.path}>
                          <label>
                            <input type="checkbox" checked={picked.includes(f.path)} onChange={() => toggle(f.path)} />
                            <span>
                              <b>{f.label}</b>
                              <span className="mono note">{f.path}</span>
                            </span>
                          </label>
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </div>
            )}
            {how === "browse" && <FileBrowser picked={picked} toggle={toggle} />}
            {how === "upload" && <UploadBox multiple busy={busy} onFiles={(files) => void upload(files)} />}
            {how === "paste" && (
              <form
                className="chooser"
                onSubmit={(e) => {
                  e.preventDefault();
                  act(
                    send<ImportReview>("POST", "/world/import/paste", { ...target, name: pasteName, text: pasted, kind: kind || null }),
                    (r) => {
                      setProblems(r.problems);
                      if (r.problems.length > 0) return;
                      setReview(r);
                      setPasted("");
                      setPasteName("");
                      const left = r.pasted?.left_out ?? 0;
                      setNote(
                        `Kept as ${r.pasted?.path ?? "a file in this world"}.` +
                          (left > 0 ? ` ${left} ${left === 1 ? "value that looked like a credential was" : "values that looked like credentials were"} left out of it.` : ""),
                      );
                    },
                  );
                }}
              >
                <label className="field">
                  What to call it
                  <input type="text" className="mono" value={pasteName} placeholder="helpdesk-api" onChange={(e) => setPasteName(e.target.value.trim())} />
                </label>
                <label className="field">
                  The file&rsquo;s text: JSON or YAML
                  <textarea rows={10} value={pasted} spellCheck={false} onChange={(e) => setPasted(e.target.value)} />
                </label>
                <p className="note">
                  It is kept as a file in this world&rsquo;s <span className="mono">imports/</span> folder, with anything that looks like
                  a credential left out.
                </p>
                <div className="toolbar">
                  <button type="submit" className="primary" disabled={busy || !pasted.trim() || !pasteName}>
                    {busy ? "Reading…" : "Read what was pasted"}
                  </button>
                </div>
              </form>
            )}
            {how === "type" && (
              <form
                className="chooser"
                onSubmit={(e) => {
                  e.preventDefault();
                  read(
                    paths
                      .split("\n")
                      .map((p) => p.trim())
                      .filter(Boolean),
                  );
                }}
              >
                <label className="field">
                  Files on this computer or https addresses, one per line
                  <textarea rows={4} style={{ width: "100%" }} value={paths} onChange={(e) => setPaths(e.target.value)} spellCheck={false} />
                </label>
                <div className="toolbar">
                  <button type="submit" className={shown ? "" : "primary"} disabled={busy || !paths.trim()}>
                    {busy ? "Reading…" : "Read the files"}
                  </button>
                </div>
              </form>
            )}
            <div className="toolbar chooser-foot">
              <label className="field">
                Kind of file
                <select value={kind} onChange={(e) => setKind(e.target.value)}>
                  <option value="">Recognize each file</option>
                  {(kinds.data ?? []).map((k) => (
                    <option key={k.name} value={k.name}>
                      {k.label}
                    </option>
                  ))}
                </select>
              </label>
              {(how === "found" || how === "browse") && (
                <button type="button" className="primary" disabled={busy || picked.length === 0} onClick={() => read(picked)}>
                  {busy ? "Reading…" : picked.length > 1 ? `Read ${picked.length} files` : "Read the file"}
                </button>
              )}
            </div>
          </section>
          {shown && <Review review={shown} busy={busy} decide={decide} />}
        </>
      )}
    </>
  );
}

function Review({ review, busy, decide }: { review: ImportReview; busy: boolean; decide: (subject: string, decision: string) => void }) {
  const r = review;
  return (
    <>
      <div className="stats" aria-label="Totals" style={{ margin: "20px 0" }}>
        <div className="stat">
          <b>{r.found}</b>things found
        </div>
        <div className="stat">
          <b>{r.buildable}</b>can be built now
        </div>
        <div className={`stat ${r.open_conflicts ? "bad" : ""}`}>
          <b>{r.open_conflicts}</b>
          {r.open_conflicts === 1 ? "disagreement" : "disagreements"} to settle
        </div>
        <div className="stat">
          <b>{r.sources.length}</b>
          {r.sources.length === 1 ? "file" : "files"} read
        </div>
      </div>
      {r.conflicts.map((c) => (
        <Conflict key={c.id} conflict={c} busy={busy} decide={decide} />
      ))}
      <section className="card flush" aria-labelledby="findings-title" style={{ marginTop: 20 }}>
        <div className="card-head">
          <h2 id="findings-title" style={{ margin: 0 }}>
            Findings
          </h2>
        </div>
        <table>
          <thead>
            <tr>
              <th scope="col">Found</th>
              <th scope="col">Kind</th>
              <th scope="col">Came from</th>
              <th scope="col">What we understood</th>
              <th scope="col">Your decision</th>
            </tr>
          </thead>
          <tbody>
            {r.findings.map((f) => (
              <Row key={f.id} finding={f} words={r.words} busy={busy} decide={decide} />
            ))}
          </tbody>
        </table>
      </section>
      <div className="grid" style={{ marginTop: 20 }}>
        <section className="card wide" aria-labelledby="sources-title">
          <h2 id="sources-title">What was read</h2>
          <dl className="facts stacked">
            {r.sources.map((s) => (
              <Fragment key={`${s.importer}-${s.file}`}>
                <dt>
                  {s.label} <span className="mono note">{s.file}</span>
                </dt>
                <dd>
                  {s.summary}
                  {s.skipped_secrets > 0 &&
                    `. ${s.skipped_secrets} secret ${s.skipped_secrets === 1 ? "value" : "values"} skipped, none stored`}
                  {s.skipped_people > 0 && `. ${s.skipped_people} person ${s.skipped_people === 1 ? "detail" : "details"} not read`}
                </dd>
              </Fragment>
            ))}
          </dl>
        </section>
        <section className="card narrow" aria-labelledby="gaps-title">
          <h2 id="gaps-title">What no file could tell us</h2>
          <dl className="facts">
            {r.gaps.map((g) => (
              <Fragment key={g.what}>
                <dt>{g.what}</dt>
                <dd>{g.why}</dd>
              </Fragment>
            ))}
          </dl>
        </section>
      </div>
    </>
  );
}

function Conflict({
  conflict,
  busy,
  decide,
}: {
  conflict: ImportConflict;
  busy: boolean;
  decide: (subject: string, decision: string) => void;
}) {
  const c = conflict;
  return (
    <section className={c.settled ? "card" : "notice"} aria-labelledby={`conflict-${c.id}`} style={{ marginTop: 12 }}>
      <p id={`conflict-${c.id}`}>
        <b>
          {c.settled ? "Settled: " : ""}
          {c.choices.length === 2 ? "Two" : c.choices.length} sources disagree on the {c.field} for {c.label}.
        </b>
      </p>
      <fieldset className="choice">
        <legend>Which {c.field} does the agent use?</legend>
        {c.choices.map((choice) => (
          <label key={choice.value}>
            <input
              type="radio"
              name={`conflict-${c.id}`}
              checked={c.settled === choice.value}
              disabled={busy}
              onChange={() => decide(c.id, choice.value)}
            />
            <span>
              <span className="mono">{choice.value}</span> <span className="note">from {choice.sources.join("; ")}</span>
            </span>
          </label>
        ))}
      </fieldset>
    </section>
  );
}

function Row({
  finding,
  words,
  busy,
  decide,
}: {
  finding: ImportFinding;
  words: Record<string, string>;
  busy: boolean;
  decide: (subject: string, decision: string) => void;
}) {
  const f = finding;
  const unavailable = f.tools.filter((t) => !t.mapped);
  return (
    <tr>
      <th scope="row">
        {f.label}
        {f.hostname && <div className="mono note">{f.hostname}</div>}
        {!f.hostname && f.suggested_hostname && <Hostname finding={f} busy={busy} decide={decide} />}
      </th>
      <td>{f.kind_label}</td>
      <td className="note">{f.sources.join("; ")}</td>
      <td>
        {f.understood}
        {f.tools.length > 0 && (
          <div className="note">
            {f.tools.length - unavailable.length} of {f.tools.length} tools served.
            {unavailable.length > 0 && (
              <>
                {" "}
                Unavailable:{" "}
                {unavailable.map((t, i) => (
                  <span key={t.name}>
                    {i > 0 && ", "}
                    <span className="mono">{t.name}</span> ({t.reason})
                  </span>
                ))}
              </>
            )}
          </div>
        )}
      </td>
      <td>
        <select aria-label={`Decision for ${f.label}`} value={f.decision} disabled={busy} onChange={(e) => decide(f.id, e.target.value)}>
          {f.options.map((o) => (
            <option key={o} value={o}>
              {words[o] ?? o}
            </option>
          ))}
        </select>
        {f.proposed && <div className="note">Proposed</div>}
      </td>
    </tr>
  );
}

/** A name a kept file can have, from the name of the file chosen. */
export function uploadName(file: string): string {
  const stem = file.replace(/\.(json|ya?ml|tfstate)$/i, "").toLowerCase();
  return stem.replace(/[^a-z0-9.-]+/g, "-").replace(/^[^a-z0-9]+|[^a-z0-9]+$/g, "") || "description";
}

/** Files from the computer's own picker, or dropped on the box. */
export function UploadBox(props: { multiple?: boolean; busy?: boolean; chosen?: string; onFiles: (files: File[]) => void }) {
  const [over, setOver] = useState(false);
  const take = (list: FileList | null) => {
    const files = [...(list ?? [])];
    if (files.length > 0) props.onFiles(props.multiple ? files : files.slice(0, 1));
  };
  return (
    <div className="chooser">
      <label
        className={`upload${over ? " over" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          take(e.dataTransfer.files);
        }}
      >
        <b>{props.multiple ? "Choose files, or drop them here" : "Choose a file, or drop it here"}</b>
        <span className="note">JSON or YAML{props.multiple ? ", Terraform state or a CloudFormation template" : ""}.</span>
        <input
          type="file"
          accept=".json,.yaml,.yml,.tfstate,application/json,text/yaml"
          multiple={props.multiple}
          disabled={props.busy}
          onChange={(e) => {
            take(e.target.files);
            e.target.value = "";
          }}
        />
      </label>
      {props.chosen && (
        <p className="note" role="status">
          Chosen: <span className="mono">{props.chosen}</span>
        </p>
      )}
      <p className="note">
        The file is read by your browser and its text is kept in this world&rsquo;s <span className="mono">imports/</span> folder, with
        anything that looks like a credential left out. The file itself stays where it is.
      </p>
    </div>
  );
}

/** Files of the kinds an import reads, by name, in the folders the portal may list. */
export function FileBrowser({ picked, toggle, single }: { picked: string[]; toggle: (path: string) => void; single?: boolean }) {
  const [at, setAt] = useState("");
  const found = useApi<FolderList>(`/folders?files=true&path=${encodeURIComponent(at)}`);
  const list = found.data;
  return (
    <div className="chooser">
      <div className="folder-head">
        <span className="mono">{list?.path ?? "…"}</span>
        <button type="button" className="small" disabled={!list?.parent} onClick={() => list?.parent && setAt(list.parent)}>
          Up
        </button>
      </div>
      <ErrorBox error={found.error} />
      {list && (
        <ul className="file-list">
          {list.folders.length + list.files.length === 0 && <li className="muted">Nothing an import reads is in here.</li>}
          {list.folders.map((f) => (
            <li key={f.path}>
              <button type="button" className="link" onClick={() => setAt(f.path)}>
                {f.name}/
              </button>
            </li>
          ))}
          {list.files.map((f) => (
            <li key={f.path}>
              <label>
                <input
                  type={single ? "radio" : "checkbox"}
                  name={single ? "browsed-file" : undefined}
                  checked={picked.includes(f.path)}
                  onChange={() => toggle(f.path)}
                />
                <span className="mono">{f.name}</span>
              </label>
            </li>
          ))}
        </ul>
      )}
      <p className="note">Your home folder and this world&rsquo;s folder. Files are listed by name; none is opened until you read it.</p>
    </div>
  );
}

/** A system no file gave a hostname for: one is suggested, and the person's own is taken. */
function Hostname({ finding, busy, decide }: { finding: ImportFinding; busy: boolean; decide: (subject: string, decision: string) => void }) {
  const [host, setHost] = useState(finding.suggested_hostname ?? "");
  return (
    <form
      className="hostname"
      onSubmit={(e) => {
        e.preventDefault();
        if (host.trim()) decide(`${finding.id}.hostname`, host.trim());
      }}
    >
      <label className="field">
        Hostname for {finding.label}
        <input type="text" className="mono" value={host} onChange={(e) => setHost(e.target.value)} />
        <span className="note">No file gave one. The agent will reach it at this name.</span>
      </label>
      <button type="submit" className="small primary" disabled={busy || !host.trim()}>
        Use this name
      </button>
    </form>
  );
}

/** Which world the import is for: the one served, another on this computer, or a new one. */
function Target(props: {
  worlds: WorldEntry[];
  folder: string;
  now: WorldEntry | undefined;
  busy: boolean;
  moving: boolean;
  onChoose: (folder: string, fresh: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const isNow = (w: WorldEntry) => (props.folder ? w.folder === props.now?.folder : w.current);
  const words = (w: WorldEntry) =>
    w.current ? "The world served now" : w.state === "draft" ? "Still being defined" : "Another world on this computer";
  return (
    <section className="card target" aria-labelledby="target-title">
      <div className="target-head">
        <div>
          <span className="label" id="target-title">
            This import is for
          </span>
          <b>{props.now?.name ?? props.folder}</b>
          <span className="note">{props.now ? words(props.now) : "A new world"}</span>
        </div>
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Keep it" : "Choose another world"}
        </button>
      </div>
      {open && (
        <>
          <ul className="pick-list" aria-label="Worlds on this computer">
            {props.worlds.map((w) => (
              <li key={w.folder}>
                <label>
                  <input
                    type="radio"
                    name="target"
                    checked={isNow(w)}
                    disabled={props.busy}
                    onChange={() => {
                      setOpen(false);
                      props.onChoose(w.current ? "" : w.folder, false);
                    }}
                  />
                  <span className="what">
                    <b>{w.name}</b>
                    <span className="note">
                      {w.company ? `${w.company}. ` : ""}
                      {words(w)}
                    </span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
          <form
            className="toolbar"
            onSubmit={(e) => {
              e.preventDefault();
              setOpen(false);
              props.onChoose(name.trim(), true);
            }}
          >
            <label className="field" style={{ flex: "1 1 280px" }}>
              Or a new world: a folder name beside this one, or a full path
              <input type="text" value={name} placeholder="acme-ops" onChange={(e) => setName(e.target.value)} />
            </label>
            <button type="submit" disabled={props.busy || !name.trim()}>
              Create a new world from it
            </button>
          </form>
          <p className="note">
            {props.moving
              ? "What you have read goes with it: the files are read again for that world, and your choices are kept where they still apply."
              : "A review compares the files with the world they are for, so choose before reading them."}
          </p>
        </>
      )}
    </section>
  );
}

function Applied({ applied, other, folder }: { applied: ImportApplied; other: string; folder: string }) {
  const navigate = useNavigate();
  const [job, setJob] = useState<BuildJob>();
  const [error, setError] = useState<PortalError>();
  useEffect(() => {
    if (!job?.running) return;
    const timer = window.setInterval(() => {
      get<BuildJob>("/worlds/create")
        .then(setJob)
        .catch(() => undefined);
    }, 1500);
    return () => window.clearInterval(timer);
  }, [job?.running]);
  const build = () => {
    setError(undefined);
    send<BuildJob>("POST", "/world/build", {})
      .then(setJob)
      .catch((err: unknown) => err instanceof PortalError && setError(err));
  };
  const done = job && !job.running && !job.error;
  return (
    <section className="card" aria-labelledby="applied-title">
      <h2 id="applied-title">{other ? `Applied to ${other}` : "Applied to mirror.yaml"}</h2>
      {applied.changes.length === 0 ? (
        <p>Nothing changed: the definition already holds everything the import says.</p>
      ) : (
        <ul>
          {applied.changes.map((c, i) => (
            <li key={i}>{c.what}</li>
          ))}
        </ul>
      )}
      <p className="note">
        Each entry is traced to the facts it came from (<code>mirror world import provenance</code>). The world is what the definition
        says once it is built again: here, or with <code>mirror world create</code>.
      </p>
      <ErrorBox error={error ?? (job?.error ? new PortalError(400, job.error) : undefined)} />
      {job && (
        <ol className="build-steps" aria-label="Building the world" role="status">
          {job.steps.map((step, i) => (
            <li key={i}>{step}</li>
          ))}
          {job.running && <li>Working…</li>}
          {done && <li>Built.</li>}
        </ol>
      )}
      {other ? (
        <>
          <div className="toolbar">
            <button
              type="button"
              className="primary"
              onClick={() =>
                void send<unknown>("POST", "/worlds/switch", { folder })
                  .then(() => navigate("/environment"))
                  .catch((err: unknown) => err instanceof PortalError && setError(err))
              }
            >
              Switch to {other}
            </button>
            <Link className="button" to="/worlds">
              Back to Worlds
            </Link>
          </div>
          <p className="note">The portal serves one world at a time. Switch to {other} to see it and build it.</p>
        </>
      ) : (
        <>
      <div className="toolbar">
            {!done && (
              <button type="button" className="primary" disabled={job?.running} onClick={build}>
                {job?.running ? "Building…" : "Build the world now"}
              </button>
            )}
            <Link className={done ? "button primary" : "button"} to="/environment">
              Open the environment map
            </Link>
          </div>
          {!job && (
            <p className="note">
              Building takes the engine for some minutes and replaces what the last world built on this computer kept there.
            </p>
          )}
        </>
      )}
    </section>
  );
}
