// SPDX-License-Identifier: Apache-2.0
// Every `mirror` command, read from the program itself, and the common jobs they are used
// for. A reference: nothing here runs a command.

import { useEffect, useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useApi } from "../api";
import type { Guide, GuideCommand, Where } from "../types";
import { ErrorBox, Loading, PageHead } from "../ui";

const WHERE_SHORT: Record<Where, string> = {
  anywhere: "Any folder",
  world: "In a world's folder",
  new: "Makes a folder",
};

const GROUPS: [string, string][] = [
  ["engine", "The engine: the sealed virtual machine on this computer"],
  ["world", "Worlds: define, build, fill and expose"],
  ["model", "Models: the one way out of the sandbox"],
  ["agent", "Agents: onboard and check"],
  ["system", "Systems: what the agent meets"],
  ["set", "Rules, visibility and grants"],
  ["scenario", "Scenarios"],
  ["snapshot", "Snapshots"],
  ["catalog", "The app catalog"],
  ["mcp", "The operator's MCP server"],
];

function groupOf(command: GuideCommand): string {
  const first = command.name.split(" ")[0] ?? "";
  if (first === "unset") return "set";
  return command.name.includes(" ") ? first : "";
}

function matches(text: string, query: string): boolean {
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => text.toLowerCase().includes(word));
}

function CommandRow({ command }: { command: GuideCommand }) {
  // The summary is the help's first sentence: opened, a row adds only what follows it.
  const rest = command.help.startsWith(command.summary)
    ? command.help.slice(command.summary.length).trim()
    : command.help;
  return (
    <li id={`cmd-${command.name.replace(/ /g, "-")}`}>
      <details>
        <summary>
          <code>{command.usage}</code>
          <span className="tag">{WHERE_SHORT[command.where]}</span>
          <span className="muted">{command.summary}</span>
        </summary>
        {rest ? <p>{rest}</p> : null}
        <p className="muted">Run it: {command.where_words.toLowerCase()}.</p>
        {command.options.length ? (
          <dl className="flags">
            {command.options.map((option) => (
              <div key={option.flags}>
                <dt>
                  <code>{option.flags}</code>
                </dt>
                <dd>{option.help}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="muted">It takes no options.</p>
        )}
      </details>
    </li>
  );
}

export function Commands() {
  const guide = useApi<Guide>("/commands");
  const [query, setQuery] = useState("");
  const { hash } = useLocation();

  // A link to one job (#remote) opens at it, once the page has its content.
  useEffect(() => {
    if (guide.data && hash)
      document.getElementById(hash.slice(1))?.scrollIntoView();
  }, [guide.data, hash]);

  const jobs = useMemo(
    () =>
      (guide.data?.jobs ?? []).filter((job) =>
        matches(
          [
            job.title,
            job.when,
            ...job.steps.flatMap((s) => [s.command, s.why]),
          ].join(" "),
          query,
        ),
      ),
    [guide.data, query],
  );
  const commands = useMemo(
    () =>
      (guide.data?.commands ?? []).filter((c) =>
        matches(
          [
            c.usage,
            c.help,
            ...c.options.flatMap((o) => [o.flags, o.help]),
          ].join(" "),
          query,
        ),
      ),
    [guide.data, query],
  );
  const groups: [string, string][] = [["", "Day to day"], ...GROUPS];

  return (
    <>
      <PageHead
        title="Commands"
        sub="Everything the mirror does can be done from a terminal. Jobs first, then every command."
      >
        <input
          type="search"
          aria-label="Find a command"
          placeholder="Find a command"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </PageHead>
      <ErrorBox error={guide.error} />
      {!guide.data ? (
        <Loading what="the commands" />
      ) : (
        <>
          <section className="card" aria-label="Where to run a command">
            <h3>Where to run them</h3>
            <p>
              In a terminal on this computer. Most commands act on one world, so
              run them inside that world's folder (the one that holds{" "}
              <code>mirror.yaml</code>), or anywhere with{" "}
              <code>mirror --project &lt;folder&gt; …</code>. Commands for the
              engine and the catalogs work in any folder. Each command below
              says which. Add <code>--help</code> to any command for the same
              text there.
            </p>
            <dl className="flags">
              {guide.data.everywhere.map((option) => (
                <div key={option.flags}>
                  <dt>
                    <code>{option.flags}</code>
                  </dt>
                  <dd>{option.help}</dd>
                </div>
              ))}
            </dl>
          </section>

          <h2>What do you want to do?</h2>
          {jobs.length === 0 ? <p className="muted">No job matches.</p> : null}
          <div className="jobs">
            {jobs.map((job) => (
              <section
                key={job.id}
                id={job.id}
                className="card job"
                aria-label={job.title}
              >
                <h3>{job.title}</h3>
                <p className="muted">
                  {job.when}{" "}
                  <span className="tag">{WHERE_SHORT[job.where]}</span>
                </p>
                <ol className="commands">
                  {job.steps.map((step) => (
                    <li key={step.command}>
                      <code>{step.command}</code>
                      <span className="muted">{step.why}</span>
                    </li>
                  ))}
                </ol>
                {job.screen ? (
                  <p>
                    In the portal:{" "}
                    <Link to={job.screen}>{job.screen_words}</Link>
                  </p>
                ) : null}
              </section>
            ))}
          </div>

          <h2>Every command</h2>
          {commands.length === 0 ? (
            <p className="muted">No command matches.</p>
          ) : null}
          {groups.map(([key, title]) => {
            const rows = commands.filter((c) => groupOf(c) === key);
            if (!rows.length) return null;
            return (
              <section
                key={key || "top"}
                className="card flush reference"
                aria-label={title}
              >
                <div className="card-head">
                  <h3>{title}</h3>
                </div>
                <ul>
                  {rows.map((command) => (
                    <CommandRow key={command.name} command={command} />
                  ))}
                </ul>
              </section>
            );
          })}
        </>
      )}
    </>
  );
}
