"use client";

import type { LucideIcon } from "lucide-react";
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import Link from "next/link";
import { useShell } from "./Shell";

export type NavItem = {
  key: string;
  label: string;
  icon: LucideIcon;
  active?: boolean;
  href?: string;
  onClick?: () => void;
  count?: number | string | null;
  countTone?: "sig" | "muted";
  dot?: string;          // a status colour (e.g. camera recording / paused / offline)
  meta?: string;         // a quiet second line
  disabled?: boolean;
};
export type NavSection = { label: string; items: NavItem[] };

/** Secondary navigation for a workspace: a vertical rail of grouped blocks. Primary navigation lives in the top bar. */
export function SideNav({ title, subtitle, icon: Head, sections, children }:
  { title: string; subtitle?: string; icon: LucideIcon; sections: NavSection[]; children?: React.ReactNode }) {
  const { navCollapsed, toggleNav } = useShell();
  return (
    <aside className="sidenav" data-collapsed={navCollapsed || undefined} aria-label={`${title} navigation`}>
      <div className="sn-head">
        <span className="sn-tile"><Head aria-hidden="true" /></span>
        <div className="sn-titles">
          <div className="sn-title">{title}</div>
          {subtitle && <div className="sn-sub">{subtitle}</div>}
        </div>
      </div>
      <nav className="sn-body">
        {sections.filter((s) => s.items.length).map((s) => (
          <div key={s.label} className="sn-sec">
            <p className="sn-label">{s.label}</p>
            <ul>
              {s.items.map((it) => <li key={it.key}><Item it={it} collapsed={navCollapsed} /></li>)}
            </ul>
          </div>
        ))}
        {children && <div className="sn-extra">{children}</div>}
      </nav>
      <button className="sn-collapse" onClick={toggleNav} aria-label={navCollapsed ? "Expand navigation" : "Collapse navigation"}
        title={navCollapsed ? "Expand navigation" : "Collapse navigation"}>
        {navCollapsed ? <PanelLeftOpen aria-hidden="true" /> : <PanelLeftClose aria-hidden="true" />}
        <span>Collapse</span>
      </button>
    </aside>
  );
}

function Item({ it, collapsed }: { it: NavItem; collapsed: boolean }) {
  const Ico = it.icon;
  const tip = collapsed ? [it.label, it.count != null && it.count !== "" ? String(it.count) : "", it.meta ?? ""].filter(Boolean).join(" · ") : it.meta;
  const body = (
    <>
      <span className="sn-ico">
        <Ico aria-hidden="true" />
        {it.dot && <span className="sn-dot" style={{ background: it.dot }} />}
      </span>
      <span className="sn-text">
        <span className="sn-name">{it.label}</span>
        {it.meta && <span className="sn-meta">{it.meta}</span>}
      </span>
      {it.count != null && it.count !== "" && <span className={`sn-count${it.countTone === "sig" ? " sig" : ""}`}>{it.count}</span>}
    </>
  );
  const props = { className: "sn-item", "aria-current": it.active ? ("page" as const) : undefined, title: tip };
  if (it.href) return <Link href={it.href} {...props}>{body}</Link>;
  return <button type="button" {...props} onClick={it.onClick} disabled={it.disabled}>{body}</button>;
}
