// Icons come from Lucide (lucide-react, bundled at build time, so the console stays air-gapped). Components keep using
// <Icon name="…"/> for the small functional icons; navigation imports Lucide icons directly.
import type { LucideIcon, LucideProps } from "lucide-react";
import {
  Cctv, Check, ChevronDown, ChevronUp, Circle, CircleX, Clock, ExternalLink, FileText, Grid2x2, Layers, LayoutGrid, List,
  Maximize2, Pause, Play, Plus, RefreshCw, Rows2, Scan, Search, SendHorizontal, Settings, Share2, Square, Trash2,
  TriangleAlert, X,
} from "lucide-react";

const I = {
  search: Search, settings: Settings, single: Square, split: Rows2, quad: Grid2x2, fit: Scan, maximise: Maximize2,
  layers: Layers, close: X, up: ChevronUp, down: ChevronDown, play: Play, check: Check, x: CircleX, warn: TriangleAlert,
  clock: Clock, dot: Circle, refresh: RefreshCw, grid: LayoutGrid, external: ExternalLink, send: SendHorizontal,
  graph: Share2, page: FileText, pause: Pause, list: List, camera: Cctv, plus: Plus, trash: Trash2,
} satisfies Record<string, LucideIcon>;

export type IconName = keyof typeof I;

export function Icon({ name, className, ...rest }: { name: IconName } & LucideProps) {
  const C = I[name];
  const filled = name === "dot" || name === "play";
  return <C aria-hidden="true" strokeWidth={1.8} className={`${filled ? "fill " : ""}${className ?? ""}`.trim()} {...rest} />;
}
