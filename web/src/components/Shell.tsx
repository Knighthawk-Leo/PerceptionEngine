"use client";

import type { LucideIcon } from "lucide-react";
import { BrainCircuit, Cctv, Film, MessageSquareText, Moon, Search, Settings, ShieldAlert, Sun, Workflow } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { Status } from "@/lib/api";
import { postJSON } from "@/lib/api";
import { usePoll } from "@/lib/hooks";
import { Dock } from "./Dock";

export const WORKSPACES: readonly { href: string; label: string; key: string; icon: LucideIcon }[] = [
  { href: "/live", label: "Live", key: "1", icon: Cctv },
  { href: "/clips", label: "Clips", key: "2", icon: Film },
  { href: "/ask", label: "Ask", key: "3", icon: MessageSquareText },
  { href: "/alerts", label: "Alerts", key: "4", icon: ShieldAlert },
  { href: "/knowledge", label: "Knowledge", key: "5", icon: BrainCircuit },
  { href: "/pipeline", label: "Pipeline", key: "6", icon: Workflow },
];

type Layout = "single" | "split" | "quad";
type Theme = "dark" | "light";
type Ctx = {
  status: Status | null; reloadStatus: () => void;
  layout: Layout; setLayout: (l: Layout) => void;
  openPalette: (q?: string) => void;
  navCollapsed: boolean; toggleNav: () => void;
  theme: Theme; setTheme: (t: Theme) => void;
};
const ShellCtx = createContext<Ctx>({ status: null, reloadStatus: () => {}, layout: "split", setLayout: () => {}, openPalette: () => {},
  navCollapsed: false, toggleNav: () => {}, theme: "dark", setTheme: () => {} });
export const useShell = () => useContext(ShellCtx);

const store = { get: (k: string) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* storage unavailable */ } } };

export function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { data: status, reload } = usePoll<Status>("/api/console/status", 10_000);
  const [layout, setLayoutState] = useState<Layout>("split");
  const [palette, setPalette] = useState<string | null>(null);
  const [navCollapsed, setNavCollapsed] = useState(false);
  const [theme, setThemeState] = useState<Theme>("dark");

  useEffect(() => {
    const l = store.get("vr.layout") as Layout | null;
    if (l) setLayoutState(l);
    if (store.get("vr.sidenav") === "collapsed") setNavCollapsed(true);
    setThemeState((document.documentElement.dataset.theme as Theme) || "dark");
  }, []);
  const setLayout = (l: Layout) => { setLayoutState(l); store.set("vr.layout", l); };
  const toggleNav = () => setNavCollapsed((c) => { store.set("vr.sidenav", c ? "open" : "collapsed"); return !c; });
  const setTheme = (t: Theme) => { setThemeState(t); document.documentElement.dataset.theme = t; store.set("vr.theme", t); };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPalette(""); return; }
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT")) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const ws = WORKSPACES.find((w) => w.key === e.key);
      if (ws) { e.preventDefault(); router.push(ws.href); }
      else if (e.key === "7") { e.preventDefault(); router.push("/settings"); }
      else if (e.key === "[") { e.preventDefault(); toggleNav(); }
      else if (e.key === "l" && pathname.startsWith("/live")) {
        setLayout(layout === "single" ? "split" : layout === "split" ? "quad" : "single");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const toReview = status?.totals.to_review ?? 0;
  const ctx = useMemo(() => ({ status, reloadStatus: reload, layout, setLayout, openPalette: (q = "") => setPalette(q),
    navCollapsed, toggleNav, theme, setTheme }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [status, layout, navCollapsed, theme]);

  return (
    <ShellCtx.Provider value={ctx}>
      <div className="app">
        <header className="topnav">
          <Link href="/live" className="brand" aria-label="VideoRAG home">
            <BrandMark />
            <span className="brand-name">VideoRAG</span>
            <span className="brand-tag">Video intelligence</span>
          </Link>
          <nav className="tn" aria-label="Primary">
            {WORKSPACES.map((w) => (
              <Link key={w.href} href={w.href} className="tn-item" title={`${w.label} · ${w.key}`}
                aria-current={pathname.startsWith(w.href) ? "page" : undefined}>
                <w.icon aria-hidden="true" />
                <span>{w.label}</span>
                {w.href === "/alerts" && toReview > 0 && <span className="count" aria-label={`${toReview} to review`}>{toReview}</span>}
              </Link>
            ))}
          </nav>
          <div className="tn-right">
            <button className="cmd" onClick={() => setPalette("")} aria-label="Search or run a command, Ctrl K">
              <Search aria-hidden="true" /><span>Search or run…</span><kbd>Ctrl K</kbd>
            </button>
            <SystemPill status={status} />
            <button className="tn-icon" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
              aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"} title={theme === "dark" ? "Light theme" : "Dark theme"}>
              {theme === "dark" ? <Sun aria-hidden="true" /> : <Moon aria-hidden="true" />}
            </button>
            <Link className="tn-item" href="/settings" title="Settings · 7" aria-current={pathname.startsWith("/settings") ? "page" : undefined}>
              <Settings aria-hidden="true" /><span>Settings</span>
            </Link>
          </div>
        </header>
        <div className="workspace">{children}</div>
        <Dock status={status} />
      </div>
      {palette !== null && <Palette initial={palette} onClose={() => setPalette(null)} />}
    </ShellCtx.Provider>
  );
}

/** The mark: an eye-shaped lens on a crimson tile. */
function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 28 28" aria-hidden="true">
      <defs>
        <linearGradient id="vr-mark" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#EC3533" /><stop offset="1" stopColor="#9E0F0E" />
        </linearGradient>
      </defs>
      <rect width="28" height="28" rx="7" fill="url(#vr-mark)" />
      <path d="M5 14c2.6-4.1 5.6-6.2 9-6.2s6.4 2.1 9 6.2c-2.6 4.1-5.6 6.2-9 6.2S7.6 18.1 5 14z" fill="none" stroke="#fff" strokeWidth="1.7" strokeLinejoin="round" />
      <circle cx="14" cy="14" r="3.1" fill="#fff" />
    </svg>
  );
}

/** Recording state at a glance; the dock carries the detail. */
function SystemPill({ status }: { status: Status | null }) {
  const cams = status?.cameras ?? [];
  const active = cams.filter((c) => c.enabled);
  const offline = active.filter((c) => !c.online).length;
  const [tone, text] = !status ? ["neutral", "Connecting"]
    : !active.length ? ["neutral", "Recording paused"]
    : offline ? ["bad", `${offline} camera${offline > 1 ? "s" : ""} offline`]
    : ["ok", `Live · ${active.length} camera${active.length > 1 ? "s" : ""}`];
  return <span className={`sys-pill ${tone}`} role="status"><span className="pulse" />{text}</span>;
}

/* ---- command palette: go to a workspace, ask, search, open a clip, re-learn ------------------- */

type Cmd = { id: string; label: string; hint?: string; run: () => void };

function Palette({ initial, onClose }: { initial: string; onClose: () => void }) {
  const router = useRouter();
  const [q, setQ] = useState(initial);
  const [sel, setSel] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { input.current?.focus(); }, []);

  const go = (href: string) => { router.push(href); onClose(); };
  const cmds: Cmd[] = useMemo(() => {
    const t = q.trim();
    const out: Cmd[] = [];
    if (t) {
      if (/^\d+$/.test(t)) out.push({ id: "clip", label: `Open clip ${t}`, hint: "Clips", run: () => go(`/clips?id=${t}`) });
      out.push({ id: "ask", label: `Ask: “${t}”`, hint: "Ask", run: () => go(`/ask?q=${encodeURIComponent(t)}`) });
      out.push({ id: "search", label: `Search clips for “${t}”`, hint: "Clips", run: () => go(`/clips?q=${encodeURIComponent(t)}`) });
    }
    for (const w of WORKSPACES) out.push({ id: w.href, label: `Go to ${w.label}`, hint: w.key, run: () => go(w.href) });
    out.push({ id: "/settings", label: "Go to Settings", hint: "7", run: () => go("/settings") });
    out.push({ id: "graph", label: "Open knowledge graph", hint: "Knowledge", run: () => go("/knowledge?view=graph") });
    out.push({ id: "relearn", label: "Re-learn patterns and rules now", hint: "Knowledge", run: () => { postJSON("/api/kb/refresh", { induce: true }); onClose(); } });
    out.push({ id: "review", label: "Show alerts to review", hint: "Alerts", run: () => go("/alerts?queue=review") });
    const low = t.toLowerCase();
    return t ? out.filter((c) => ["clip", "ask", "search"].includes(c.id) || c.label.toLowerCase().includes(low)) : out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);
  useEffect(() => setSel(0), [q]);

  return (
    <div className="scrim" onMouseDown={onClose}>
      <div className="palette" role="dialog" aria-label="Go to or run" onMouseDown={(e) => e.stopPropagation()}>
        <input ref={input} value={q} placeholder="Ask a question, search clips, type a clip number or a workspace…"
          aria-label="Command" onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
            else if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(s + 1, cmds.length - 1)); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)); }
            else if (e.key === "Enter") cmds[sel]?.run();
          }} />
        <ul role="listbox" aria-label="Commands">
          {cmds.map((c, i) => (
            <li key={c.id}>
              <button role="option" aria-selected={i === sel} onMouseEnter={() => setSel(i)} onClick={c.run}>
                {c.label}{c.hint && <span className="kbd">{c.hint}</span>}
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
