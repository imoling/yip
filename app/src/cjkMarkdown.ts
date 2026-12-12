// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 中文加粗：CommonMark 规定收尾的 ** 前面是标点时，后面得跟空格或标点才算收尾。
// 中文不空格，「**读者：**正在评估」就整段原样露出星号。解析前把这一对记号里末尾的标点挪到记号外面
// （「**读者**：正在评估」），字一样，只是标点不加粗；零宽空格不算空白，补了也没用。
// 按「一对」找：开头记号前后都不动，只改卡住的那个收尾。代码块、行内代码不碰。
// 对话（react-markdown）和文件预览（marked）共用。

const PUNCT = "：；，。、！？）」』》〉】〕’”…—·%:;,.!?)\\]}'\"";
const CJK = "\\u3040-\\u30ff\\u3400-\\u9fff\\uf900-\\ufaff\\uff10-\\uff19\\uff21-\\uff3a\\uff41-\\uff5aA-Za-z0-9";
// 一对 ** / __ / * / _：里面不跨行、不含同一种记号；里面末尾是标点，后面紧跟汉字、字母或数字
const PAIR = new RegExp(
  `(\\*\\*|__|\\*|_)(?=\\S)((?:(?!\\1)[^\\n])*?[^\\s${PUNCT}])([${PUNCT}]+)\\1(?=[${CJK}])`, "g");

/** 一段不含代码的正文 */
function fixText(s: string): string {
  return s.replace(PAIR, (_m, mark: string, body: string, tail: string) => `${mark}${body}${mark}${tail}`);
}

/** 一行：一段一段过行内代码，`…` 里的不动 */
function fixLine(s: string): string {
  if (!s.includes("*") && !s.includes("_")) return s;
  return s.split(/(`+[^`]*`+)/).map((part, i) => (i % 2 ? part : fixText(part))).join("");
}

export function cjkMarkdown(md: string): string {
  if (!md || (!md.includes("*") && !md.includes("_"))) return md;
  const out: string[] = [];
  let fence = "";
  for (const line of md.split("\n")) {
    const m = line.match(/^\s*(`{3,}|~{3,})/);
    if (m) {
      if (!fence) fence = m[1][0];
      else if (m[1][0] === fence) fence = "";
      out.push(line);
      continue;
    }
    out.push(fence || /^( {4}|\t)/.test(line) ? line : fixLine(line));
  }
  return out.join("\n");
}
