import type { Paper, Relevance } from "../types";

export const relevanceLabel: Record<Relevance, string> = {
  core: "核心",
  boundary: "边界",
  demo: "Demo",
};

export const relevanceClass: Record<Relevance, string> = {
  core: "rel-core",
  boundary: "rel-boundary",
  demo: "rel-demo",
};

export function authorsText(authors: string[], limit = 3): string {
  if (!authors.length) return "作者待补全";
  if (authors.length <= limit) return authors.join(", ");
  return `${authors.slice(0, limit).join(", ")}, et al.`;
}

export function venueTagStyle(color: string | null | undefined) {
  const value = color || "#0f766e";
  return {
    color: value,
    background: `${value}12`,
    borderColor: `${value}2b`,
  };
}

export function formatDate(value: string | null): string {
  if (!value) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date(value));
  } catch {
    return value.slice(0, 10);
  }
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(value));
  } catch {
    return value.slice(0, 16).replace("T", " ");
  }
}

export function paperSearchText(paper: Paper): string {
  return `${paper.title} ${paper.venue.display_name}`;
}
