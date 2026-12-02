// Minimal markdown for the knowledge pages (headings, quotes, lists, tables, bold/italic/code). Text is escaped
// before any formatting, so model-written content cannot inject markup.

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

function inline(t: string): string {
  return esc(t)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/(^|[\s(])[_*](.+?)[_*](?=[\s).,;:]|$)/g, "$1<i>$2</i>")
    .replace(/`(.+?)`/g, "<code>$1</code>");
}

export function renderMarkdown(src: string): string {
  const out: string[] = [];
  let list = 0;
  let table: string | null = null;
  let para: string[] = [];
  const flushPara = () => { if (para.length) { out.push(`<p>${inline(para.join(" "))}</p>`); para = []; } };
  const flush = () => { flushPara(); while (list) { out.push("</ul>"); list--; } if (table) { out.push(table + "</table>"); table = null; } };
  for (const line of src.split("\n")) {
    let m: RegExpMatchArray | null;
    if (!line.trim()) { flush(); continue; }
    if ((m = line.match(/^(#{1,3}) (.*)/))) { flush(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); continue; }
    if (line.startsWith("> ")) { flush(); out.push(`<blockquote>${inline(line.slice(2))}</blockquote>`); continue; }
    if (line.startsWith("|")) {
      if (/^\|[-| ]+\|$/.test(line)) continue;
      const cells = line.split("|").slice(1, -1).map((c) => inline(c.trim()));
      if (!table) { flush(); table = "<table><tr>" + cells.map((c) => `<th>${c}</th>`).join("") + "</tr>"; }
      else table += "<tr>" + cells.map((c) => `<td>${c}</td>`).join("") + "</tr>";
      continue;
    }
    if ((m = line.match(/^(\s*)- (.*)/))) {
      flushPara();
      const depth = m[1].length >= 2 ? 2 : 1;
      while (list < depth) { out.push("<ul>"); list++; }
      while (list > depth) { out.push("</ul>"); list--; }
      out.push(`<li>${inline(m[2])}</li>`);
      continue;
    }
    para.push(line);
  }
  flush();
  return out.join("\n");
}

export function Markdown({ source }: { source: string }) {
  return <div className="md" dangerouslySetInnerHTML={{ __html: renderMarkdown(source) }} />;
}
