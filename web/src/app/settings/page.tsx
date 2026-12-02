"use client";

import { Cctv, Keyboard, Moon, Palette, Server, Settings, Sun } from "lucide-react";
import { useRef } from "react";
import { CamerasAdmin } from "@/components/CamerasAdmin";
import { useShell } from "@/components/Shell";
import { SideNav } from "@/components/SideNav";
import { Status } from "@/components/Status";
import { useSectionSpy } from "@/lib/hooks";

const SECTIONS = ["appearance", "cameras", "models", "keyboard"];

const ROLE: Record<string, string> = {
  vlm_fast: "Watches every clip, builds camera cards, answers questions",
  mm_embed: "Video and query embeddings for clip search",
  text_embed: "Caption embeddings, vocabulary",
  llm_agent: "Question planning, summaries, pattern induction",
  reranker: "Reorders search results",
  vlm_deep: "Second opinion on alerts against normal clips",
  dynamics_embed: "V-JEPA 2 motion embeddings (local GPU)",
};

export default function SettingsPage() {
  const { status, theme, setTheme } = useShell();
  const scroller = useRef<HTMLDivElement>(null);
  const [section, go] = useSectionSpy(SECTIONS, scroller);
  const models = Object.values(status?.models ?? {});
  const down = models.filter((m) => m.configured && !m.reachable).length;

  return (
    <>
    <SideNav title="Settings" subtitle="Cameras, models and appearance" icon={Settings} sections={[
      { label: "Sections", items: [
        { key: "appearance", label: "Appearance", icon: Palette, active: section === "appearance", onClick: () => go("appearance"), meta: theme === "dark" ? "Dark theme" : "Light theme" },
        { key: "cameras", label: "Cameras", icon: Cctv, active: section === "cameras", onClick: () => go("cameras"), count: status?.cameras.length ?? null, countTone: "muted" },
        { key: "models", label: "Model servers", icon: Server, active: section === "models", onClick: () => go("models"),
          count: status ? `${models.length - down}/${models.length}` : null, countTone: down ? "sig" : "muted", dot: status ? (down ? "var(--bad)" : "var(--ok)") : undefined },
        { key: "keyboard", label: "Keyboard", icon: Keyboard, active: section === "keyboard", onClick: () => go("keyboard") },
      ] },
    ]} />
    <div className="main scroll pad" ref={scroller}>
      <div style={{ maxWidth: 1100, display: "flex", flexDirection: "column", gap: 32 }}>
        <section className="page-head">
          <h1 className="h1">Settings</h1>
          <p className="t2">Cameras are managed here. Model endpoints live in models.json, which the services re-read continuously.</p>
        </section>

        <section id="appearance">
          <p className="sec">Appearance</p>
          <div className="theme-cards" role="radiogroup" aria-label="Theme">
            {(["dark", "light"] as const).map((t) => (
              <button key={t} role="radio" aria-checked={theme === t} className={`theme-card ${t}`} onClick={() => setTheme(t)}>
                <span className="theme-swatch" aria-hidden="true"><i /><i /><i /></span>
                <span className="theme-label">{t === "dark" ? <Moon aria-hidden="true" /> : <Sun aria-hidden="true" />}{t === "dark" ? "Dark" : "Light"}</span>
              </button>
            ))}
          </div>
        </section>

        <CamerasAdmin />

        <section id="models">
          <p className="sec">Model servers</p>
          <div className="card ledger" style={{ overflow: "hidden" }}>
            <table>
              <thead><tr><th style={{ width: 140 }}>Role</th><th style={{ width: 300 }}>Model</th><th>Used for</th><th style={{ width: 172 }}>State</th></tr></thead>
              <tbody>
                {Object.entries(status?.models ?? {}).map(([role, m]) => (
                  <tr key={role} style={{ cursor: "default" }}>
                    <td className="mono" style={{ fontSize: 12 }}>{role}</td>
                    <td>{m.model}</td>
                    <td className="t2">{ROLE[role] ?? ""}</td>
                    <td>{!m.configured ? <Status tone="neutral" icon="dot">Not set</Status>
                      : m.reachable ? <Status tone="ok" icon="check">Reachable</Status>
                      : <Status tone="bad" icon="x">Unreachable</Status>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="w" style={{ marginTop: 8 }}>Thinking mode is off on every model (VIDEORAG_ALLOW_THINKING=0): each request sends enable_thinking=false. Reachability is re-checked every minute.</p>
        </section>

        <section id="keyboard">
          <p className="sec">Keyboard</p>
          <ol className="trace" style={{ paddingLeft: 0, listStyle: "none" }}>
            <li><b>1–6</b> workspaces · <b>7</b> settings · <b>Ctrl K</b> go to or run</li>
            <li><b>J / K</b> next / previous row · <b>Esc</b> close the inspector · <b>L</b> cycle the Live layout</li>
            <li><b>[</b> collapse or expand the side navigation</li>
          </ol>
        </section>
      </div>
    </div>
    </>
  );
}
