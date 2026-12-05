// SPDX-License-Identifier: Apache-2.0
// The worlds on this machine beside the current one: switch the portal to another, or
// define a new one, or destroy what one has in the engine. Every world shares the one
// engine; only one world's sandbox runs.

import { useEffect, useState } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";
import { PortalError, send, useApi } from "../api";
import { useProgress } from "../progress";
import type { WorldDestroyed, WorldEntry } from "../types";
import { ErrorBox, Loading, PageHead, capitalize } from "../ui";

/** The three things done with worlds, as tabs under the Worlds menu entry. */
export function WorldTabs() {
  return (
    <nav className="subnav" aria-label="Worlds">
      <NavLink to="/worlds" end>
        On this computer
      </NavLink>
      <NavLink to="/worlds/new">Define a new world</NavLink>
      <NavLink to="/worlds/import">Import a description</NavLink>
      <NavLink to="/worlds/agent">With your coding agent</NavLink>
    </nav>
  );
}

export function Worlds() {
  const worlds = useApi<WorldEntry[]>("/worlds");
  const navigate = useNavigate();
  const [error, setError] = useState<PortalError>();
  const [destroying, setDestroying] = useState("");
  const [destroyed, setDestroyed] = useState<WorldDestroyed>();
  const { progress } = useProgress(2000);
  const building = progress?.running ? progress.folder : "";
  const reload = worlds.reload;
  useEffect(() => {
    if (progress && !progress.running) reload(); // a world's state changes when its build ends
  }, [progress?.running, reload]); // eslint-disable-line react-hooks/exhaustive-deps
  const destroy = (w: WorldEntry) => {
    const ask =
      `Destroy ${w.name}? Its containers, volumes and snapshots are removed from the engine, with the files its build generated. ` +
      "Its mirror.yaml, agents and runs are kept, so it can be built again. This cannot be undone.";
    if (!window.confirm(ask)) return;
    setError(undefined);
    setDestroyed(undefined);
    setDestroying(w.folder);
    send<WorldDestroyed>("POST", "/worlds/destroy", { folder: w.folder })
      .then(setDestroyed)
      .catch((err: unknown) => err instanceof PortalError && setError(err))
      .finally(() => {
        setDestroying("");
        reload();
      });
  };
  // Something of the world is in the engine or on disk once a build has started.
  const built = (w: WorldEntry) => ["creating", "ready", "stale", "failed"].includes(w.state) && w.folder !== building;
  const destroyButton = (w: WorldEntry) =>
    built(w) && (
      <button type="button" className="small" disabled={destroying !== ""} onClick={() => destroy(w)}>
        {destroying === w.folder ? "Destroying…" : "Destroy"}
        <span className="skip"> {w.name}</span>
      </button>
    );
  return (
    <>
      <PageHead
        eyebrow="Companies to test in"
        title="Worlds"
        sub="Each world is a synthetic company and its systems, in a folder of its own. The portal serves one at a time."
      />
      <WorldTabs />
      <div className="ways-in">
        <Link className="way-in" to="/worlds/new">
          <span className="label">Start fresh</span>
          <b>Define a new world</b>
          <span>Six steps: a company, its systems, its people and history. From a template, named systems, or files you import.</span>
        </Link>
        <Link className="way-in" to="/worlds/import">
          <span className="label">Add to this world</span>
          <b>Import a description</b>
          <span>
            An agent&rsquo;s tool list (.mcp.json) or an OpenAPI description becomes systems of this world, after you review what was
            understood.
          </span>
        </Link>
      </div>
      <ErrorBox error={worlds.error ?? error} />
      {destroyed && (
        <p className="note" role="status">
          {destroyed.world} was destroyed. Its mirror.yaml, agents and runs are kept.
          {destroyed.sandbox_of &&
            ` The sandbox in the engine is ${destroyed.sandbox_of}\u2019s, so its containers and volumes were left: every world\u2019s share their names.`}
          {destroyed.left.length > 0 &&
            ` ${destroyed.left.length} snapshot volumes were left: another world has saved over them since, and they are that world\u2019s now.`}
        </p>
      )}
      {!worlds.data && !worlds.error && <Loading what="worlds" />}
      {worlds.data && (
        <section className="card flush" aria-labelledby="worlds-title">
          <div className="card-head">
            <h2 id="worlds-title" style={{ margin: 0 }}>
              On this computer
            </h2>
          </div>
          <table>
            <thead>
              <tr>
                <th scope="col">World</th>
                <th scope="col">Company</th>
                <th scope="col">State</th>
                <th scope="col">Folder</th>
                <th scope="col">
                  <span className="skip">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {worlds.data.map((w) => (
                <tr key={w.folder} className={w.current ? "selected" : ""}>
                  <th scope="row">{w.name}</th>
                  <td>{w.company}</td>
                  <td>
                    {w.folder === building ? (
                      <span className="tag">{progress?.what === "Applying the changes" ? "Rebuilding" : "Creating"}</span>
                    ) : (
                      <span className={`tag ${w.state === "ready" ? "good" : w.state === "failed" ? "bad" : ""}`}>{capitalize(w.state)}</span>
                    )}
                  </td>
                  <td className="mono note">{w.folder}</td>
                  <td>
                    {w.folder === building || (w.current && (w.state === "creating" || w.state === "failed")) ? (
                      <span className="row-actions">
                        {w.current && <span className="tag good">Served now</span>}
                        <Link to="/worlds/progress">{w.folder === building ? "See progress" : "See where it stopped"}</Link>
                        {destroyButton(w)}
                      </span>
                    ) : w.current ? (
                      <span className="row-actions">
                        <span className="tag good">Served now</span>
                        {destroyButton(w)}
                      </span>
                    ) : w.state === "draft" ? (
                      <span className="row-actions">
                        <Link to={`/worlds/new?folder=${encodeURIComponent(w.folder)}`}>Continue defining {w.name}</Link>
                        <button
                          type="button"
                          className="small"
                          onClick={() => {
                            if (!window.confirm(`Discard the unfinished world ${w.name}? Its answers so far are deleted; other files in its folder are left.`))
                              return;
                            setError(undefined);
                            send("DELETE", `/worlds/draft?folder=${encodeURIComponent(w.folder)}`)
                              .then(reload)
                              .catch((err: unknown) => err instanceof PortalError && setError(err));
                          }}
                        >
                          Discard<span className="skip"> {w.name}</span>
                        </button>
                      </span>
                    ) : (
                      <span className="row-actions">
                        <button
                          type="button"
                          className="small"
                          onClick={() => {
                            setError(undefined);
                            send("POST", "/worlds/switch", { folder: w.folder })
                              .then(() => navigate("/environment"))
                              .catch((err: unknown) => err instanceof PortalError && setError(err));
                          }}
                        >
                          Switch to {w.name}
                        </button>
                        {destroyButton(w)}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      <p className="note">
        Switching changes which world every screen shows. It does not start or stop a sandbox: <code>mirror up</code> in that world, or a
        run, does. Destroy removes what a world has in the engine and keeps its definition, agents and runs, as{" "}
        <code>mirror world destroy</code> does in its folder; the folder itself is yours to delete.
      </p>
    </>
  );
}
