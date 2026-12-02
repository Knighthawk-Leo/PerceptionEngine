import { Icon, type IconName } from "./Icons";
import type { Tone } from "@/lib/meaning";

/** A state is always an icon and a word, in one of four tones. */
export function Status({ tone, icon, children, title }: { tone: Tone; icon: IconName; children: React.ReactNode; title?: string }) {
  return (
    <span className={`st ${tone}`} title={title}>
      <Icon name={icon} />
      {children}
    </span>
  );
}
