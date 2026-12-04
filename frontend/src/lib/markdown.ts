export interface TocItem {
  id: string;
  text: string;
  level: number;
}

export function headingId(text: string): string {
  return text
    .toLowerCase()
    .replace(/[`*_~]/g, "")
    .replace(/[^\w一-鿿\- ]+/g, "")
    .trim()
    .replace(/\s+/g, "-");
}

export function countNoteChars(markdown: string): number {
  return markdown.replace(/\s+/g, "").length;
}

export function extractToc(markdown: string): TocItem[] {
  const items: TocItem[] = [];
  for (const line of markdown.split("\n")) {
    const match = /^(##|###)\s+(.+)$/.exec(line.trim());
    if (!match) continue;
    const text = match[2].replace(/[*_`]/g, "").trim();
    if (!text) continue;
    items.push({
      id: headingId(text),
      text,
      level: match[1].length,
    });
  }
  return items;
}
