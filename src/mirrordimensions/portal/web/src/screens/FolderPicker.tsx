// SPDX-License-Identifier: Apache-2.0
// Choose a folder on this computer without typing its path. The portal runs on this
// computer, so it lists the folders itself: names only, no file is opened.

import { useState } from "react";
import { useApi } from "../api";
import { ErrorBox } from "../ui";

interface FolderList {
  path: string;
  parent: string | null;
  buildable: boolean;
  folders: { name: string; path: string; buildable: boolean }[];
}

export function FolderPicker(props: {
  start: string;
  onChoose: (path: string) => void;
  onClose: () => void;
}) {
  const [at, setAt] = useState(props.start);
  const found = useApi<FolderList>(`/folders?path=${encodeURIComponent(at)}`);
  const list = found.data;
  return (
    <section className="card folder-picker" aria-label="Choose a folder">
      <div className="folder-head">
        <span className="mono">{list?.path ?? at ?? "…"}</span>
        <span>
          <button type="button" className="small" disabled={!list?.parent} onClick={() => list?.parent && setAt(list.parent)}>
            Up
          </button>{" "}
          <button type="button" className="small" onClick={props.onClose}>
            Close
          </button>
        </span>
      </div>
      <ErrorBox error={found.error} />
      {list ? (
        <>
          <ul>
            {list.folders.length === 0 ? <li className="muted">No folders in here.</li> : null}
            {list.folders.map((f) => (
              <li key={f.path}>
                <button type="button" className="link" onClick={() => setAt(f.path)}>
                  {f.name}
                </button>
                {f.buildable ? <span className="tag good">Has a Dockerfile</span> : null}
              </li>
            ))}
          </ul>
          <div className="folder-foot">
            <button type="button" className="primary" disabled={!list.buildable} onClick={() => props.onChoose(list.path)}>
              Use this folder
            </button>
            <span className="muted">
              {list.buildable
                ? "It has a Dockerfile: the agent's image can be built from it."
                : "This folder has no Dockerfile. Open the one that holds the agent's."}
            </span>
          </div>
        </>
      ) : null}
    </section>
  );
}
