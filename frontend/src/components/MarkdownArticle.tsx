import { Image } from "antd";
import type { ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import "katex/dist/katex.min.css";
import { headingId } from "../lib/markdown";

function textOf(children: ReactNode): string {
  if (typeof children === "string" || typeof children === "number") {
    return String(children);
  }
  if (Array.isArray(children)) return children.map(textOf).join("");
  if (children && typeof children === "object" && "props" in children) {
    return textOf((children as { props?: { children?: ReactNode } }).props?.children);
  }
  return "";
}

const components: Components = {
  h1: ({ children }) => (
    <h1 id={headingId(textOf(children))}>{children}</h1>
  ),
  h2: ({ children }) => (
    <h2 id={headingId(textOf(children))}>{children}</h2>
  ),
  h3: ({ children }) => (
    <h3 id={headingId(textOf(children))}>{children}</h3>
  ),
  img: ({ src, alt }) => (
    <div className="md-figure">
      <Image
        src={typeof src === "string" ? src : undefined}
        alt={alt || ""}
        preview
        className="md-figure-image"
      />
    </div>
  ),
  table: ({ children }) => (
    <div className="md-table-wrap">
      <table>{children}</table>
    </div>
  ),
  a: ({ href, children }) => {
    const external = Boolean(href && /^https?:/i.test(href));
    return (
      <a
        href={href}
        target={external ? "_blank" : undefined}
        rel={external ? "noreferrer" : undefined}
      >
        {children}
      </a>
    );
  },
};

export function MarkdownArticle({
  markdown,
  className = "",
}: {
  markdown: string;
  className?: string;
}) {
  return (
    <div className={`markdown-article ${className}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={components}
      >
        {markdown}
      </ReactMarkdown>
    </div>
  );
}
