"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { getJSON } from "./api";

/** Fetches `url` now and every `intervalMs` while the tab is visible. `null` url pauses. */
export function usePoll<T>(url: string | null, intervalMs = 10_000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const urlRef = useRef(url);
  urlRef.current = url;

  const load = useCallback(async () => {
    const u = urlRef.current;
    if (!u) return;
    setLoading(true);
    try {
      const d = await getJSON<T>(u);
      if (urlRef.current === u) { setData(d); setError(null); }
    } catch (e) {
      if (urlRef.current === u) setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!url) return;
    load();
    if (!intervalMs) return;
    const t = setInterval(() => { if (document.visibilityState === "visible") load(); }, intervalMs);
    return () => clearInterval(t);
  }, [url, intervalMs, load]);

  return { data, error, loading, reload: load, setData };
}

/** Global single-key shortcuts, ignored while typing in a field. */
export function useKeys(map: Record<string, (e: KeyboardEvent) => void>, deps: unknown[] = []) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const fn = map[e.key];
      if (fn) { e.preventDefault(); fn(e); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}

/** Which section of a scrolling page is in view, for a side nav of anchors. `go` scrolls to a section. */
export function useSectionSpy(ids: string[], root: React.RefObject<HTMLElement | null>, ready = true) {
  const [active, setActive] = useState(ids[0]);
  const key = ids.join(",");
  useEffect(() => {
    const el = root.current;
    if (!el || !ready) return;
    const onScroll = () => {
      const top = el.getBoundingClientRect().top;
      let cur = ids[0];
      for (const id of ids) {
        const s = document.getElementById(id);
        if (s && s.getBoundingClientRect().top - top <= 96) cur = id;
      }
      if (el.scrollTop > 0 && el.scrollTop + el.clientHeight >= el.scrollHeight - 4) cur = ids[ids.length - 1];
      setActive(cur);
    };
    onScroll();
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, root, ready]);
  const go = (id: string) => { document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" }); setActive(id); };
  return [active, go] as const;
}
