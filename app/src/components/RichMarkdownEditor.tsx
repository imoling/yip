// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 基于 Tiptap 的所见即所得 Markdown 双写编辑器：支持格式工具条、⌘S 保存、划词选区回调供批注。
import { useEffect, useRef } from "react";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import Placeholder from "@tiptap/extension-placeholder";
import { marked } from "marked";
import TurndownService from "turndown";
import { cjkMarkdown } from "../cjkMarkdown";

marked.setOptions({ gfm: true, breaks: false });

const td = new TurndownService({
  headingStyle: "atx",
  hr: "---",
  bulletListMarker: "-",
  codeBlockStyle: "fenced",
});

function mdToHtml(md: string): string {
  const out = marked.parse(cjkMarkdown(md || ""), { async: false });
  return typeof out === "string" ? out : "";
}

function htmlToMd(html: string): string {
  return td.turndown(html || "").replace(/\n{3,}/g, "\n\n");
}

function guessLineAnchor(fullMd: string, quote: string): string {
  const clean = quote.trim().split("\n")[0].slice(0, 24);
  if (!clean) return "";
  const lines = fullMd.split("\n");
  const idx = lines.findIndex((ln) => ln.includes(clean));
  return idx >= 0 ? `第 ${idx + 1} 行` : "";
}

export function RichMarkdownEditor({
  value,
  paper,
  onChange,
  onSave,
  onSelectQuote,
}: {
  value: string;
  paper?: boolean;
  onChange: (nextMd: string) => void;
  onSave: () => void;
  onSelectQuote: (sel: { quote: string; anchor: string } | null) => void;
}) {
  const lastEmitted = useRef<string>(value);
  const fullMdRef = useRef<string>(value);
  fullMdRef.current = value;

  const editor = useEditor({
    extensions: [
      StarterKit,
      Placeholder.configure({ placeholder: "直接写作，或划选文字添加批注…" }),
    ],
    content: mdToHtml(value),
    editorProps: {
      attributes: {
        class: `yip-md-prose ${paper ? "paper" : ""}`,
        spellcheck: "false",
      },
      handleKeyDown: (_view, event) => {
        if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") {
          event.preventDefault();
          onSave();
          return true;
        }
        return false;
      },
    },
    onUpdate: ({ editor: ed }) => {
      const md = htmlToMd(ed.getHTML());
      lastEmitted.current = md;
      onChange(md);
    },
    onSelectionUpdate: ({ editor: ed }) => {
      const { from, to } = ed.state.selection;
      if (to <= from) {
        onSelectQuote(null);
        return;
      }
      const quote = ed.state.doc.textBetween(from, to, "\n").trim();
      if (quote.length < 2) {
        onSelectQuote(null);
        return;
      }
      onSelectQuote({
        quote: quote.slice(0, 400),
        anchor: guessLineAnchor(fullMdRef.current, quote),
      });
    },
  });

  // 外部内容变化（切换文件、队员写回、撤销冲突载入新版）时同步到编辑器
  useEffect(() => {
    if (!editor) return;
    if (value === lastEmitted.current) return;
    lastEmitted.current = value;
    editor.commands.setContent(mdToHtml(value), { emitUpdate: false });
  }, [value, editor]);

  if (!editor) return null;

  return (
    <div className={`yip-md-wrap ${paper ? "paper" : ""}`}>
      <div className="yip-md-bar" role="toolbar" aria-label="文档格式">
        <button type="button" className={editor.isActive("heading", { level: 1 }) ? "on" : ""} onClick={() => editor.chain().focus().toggleHeading({ level: 1 }).run()}>H1</button>
        <button type="button" className={editor.isActive("heading", { level: 2 }) ? "on" : ""} onClick={() => editor.chain().focus().toggleHeading({ level: 2 }).run()}>H2</button>
        <button type="button" className={editor.isActive("heading", { level: 3 }) ? "on" : ""} onClick={() => editor.chain().focus().toggleHeading({ level: 3 }).run()}>H3</button>
        <span className="sep" />
        <button type="button" className={editor.isActive("bold") ? "on" : ""} title="加粗" onClick={() => editor.chain().focus().toggleBold().run()}><b>B</b></button>
        <button type="button" className={editor.isActive("italic") ? "on" : ""} title="斜体" onClick={() => editor.chain().focus().toggleItalic().run()}><i>I</i></button>
        <button type="button" className={editor.isActive("code") ? "on" : ""} title="行内代码" onClick={() => editor.chain().focus().toggleCode().run()}><code>{"<>"}</code></button>
        <span className="sep" />
        <button type="button" className={editor.isActive("bulletList") ? "on" : ""} title="无序列表" onClick={() => editor.chain().focus().toggleBulletList().run()}>• 列表</button>
        <button type="button" className={editor.isActive("orderedList") ? "on" : ""} title="有序列表" onClick={() => editor.chain().focus().toggleOrderedList().run()}>1. 列表</button>
        <button type="button" className={editor.isActive("blockquote") ? "on" : ""} title="引用" onClick={() => editor.chain().focus().toggleBlockquote().run()}>引用</button>
        <span className="sp" />
        <button type="button" disabled={!editor.can().undo()} title="撤销" onClick={() => editor.chain().focus().undo().run()}>撤销</button>
        <button type="button" disabled={!editor.can().redo()} title="重做" onClick={() => editor.chain().focus().redo().run()}>重做</button>
      </div>
      <div className={`yip-md-scroll ${paper ? "paper" : ""}`}>
        <div className={paper ? "st-paper yip-md-paper" : "yip-md-body"}>
          <EditorContent editor={editor} />
        </div>
      </div>
    </div>
  );
}
