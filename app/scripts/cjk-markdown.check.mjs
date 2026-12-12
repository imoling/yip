// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 中文加粗预处理的检查：用对话和文件预览实际用的两个解析器各解一遍，看加粗数和改写结果。
// 跑法：npx esbuild src/cjkMarkdown.ts --format=esm --outfile=scripts/.cjk-build.mjs && node scripts/cjk-markdown.check.mjs
import { cjkMarkdown } from "./.cjk-build.mjs";
import { marked } from "marked";
import { fromMarkdown } from "mdast-util-from-markdown";
import { gfm } from "micromark-extension-gfm";
import { gfmFromMarkdown } from "mdast-util-gfm";
const parse = (md) => fromMarkdown(md, { extensions: [gfm()], mdastExtensions: [gfmFromMarkdown()] });
const em = (t) => { let n = 0; const w = (x) => { if (x.type === "strong" || x.type === "emphasis") n++; (x.children || []).forEach(w); }; w(t); return n; };
const cases = [
  ["**主要读者：**正在评估", "**主要读者**：正在评估", 1], ["**篇幅：**3,000–4,000 字", "**篇幅**：3,000–4,000 字", 1],
  ["**主要读者**：正在评估", null, 1], ["**3,000–4,000 字**（不含", null, 1], ["*注意：*别动", "*注意*：别动", 1],
  ["- **读者：**央国企\n- **篇幅：**15 页", "- **读者**：央国企\n- **篇幅**：15 页", 2],
  ["行内 `**代码：**不动` 保留", null, 0], ["```\n**块里：**不动\n```", null, 0],
  ["**结论。**下面展开", "**结论**。下面展开", 1], ["**为什么？！**因为", "**为什么**？！因为", 1],
  ["`a` 和 **b：**c 和 `**d：**e`", "`a` 和 **b**：c 和 `**d：**e`", 1], ["没有加粗的一句话。", null, 0],
  ["读者：**央国企**的领导", null, 1], ["结论。**下面**展开", null, 1], ["（**注**）后面", null, 1],
  ["他说：*很好*，然后", null, 1], ["a_b_c 变量名", null, 0],
  ["**读者：**央国企，**篇幅：**15 页", "**读者**：央国企，**篇幅**：15 页", 2],
  ["**读者：** 央国企", null, 1], ["**注意：**", null, 1],
];
let bad = 0;
for (const [md, want0, n] of cases) {
  const want = want0 ?? md, fixed = cjkMarkdown(md);
  const a = em(parse(fixed)), b = (marked.parse(fixed).match(/<strong>|<em>/g) || []).length;
  const ok = fixed === want && a === n && b === n;
  if (!ok) bad++;
  console.log(ok ? "✓" : "✗", JSON.stringify(md), "→", JSON.stringify(fixed), "remark", a, "marked", b);
}
process.exit(bad ? 1 : 0);
