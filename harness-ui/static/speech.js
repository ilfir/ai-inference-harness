// Turns a streaming Markdown reply into sentences worth hearing. No DOM, so tests can run it in node.
"use strict";

const SpeechText = (() => {
  // One line of Markdown as plain words; "" when there is nothing to say.
  function clean(s) {
    if (/^\s*(?:[-*_]\s*){3,}$/.test(s) || /^\s*\|/.test(s)) return "";          // rules and table rows
    return s
      .replace(/^\s*(?:>\s*)*(?:#{1,6}\s+|[-*+]\s+(?:\[[ xX]\]\s+)?)?/, "")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, "")                                       // images
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")                                    // links: the text only
      .replace(/<?https?:\/\/[^\s<>)]+>?/g, "")
      .replace(/`+([^`]*)`+/g, "$1")
      .replace(/\*\*|__|~~/g, "")
      .replace(/(^|[^\p{L}\p{N}])[*_](?=\S)/gu, "$1").replace(/(\S)[*_](?![\p{L}\p{N}])/gu, "$1")
      .replace(/\\([\\`*_{}[\]()#+\-.!~|>])/g, "$1")
      .replace(/[\p{Extended_Pictographic}\u{FE0F}\u{200D}]/gu, "")
      .replace(/\(\s*\)/g, "").replace(/\s+/g, " ").trim();
  }
  const sayable = (s) => /[\p{L}\p{N}]/u.test(s);
  const open = (s) => (s.match(/`/g) || []).length % 2 || (s.match(/\*\*/g) || []).length % 2 ||
    s.lastIndexOf("[") > s.lastIndexOf("]") || /\]\([^)]*$/.test(s);
  const ABBREV = /(?:^|[\s(])(?:Mr|Mrs|Ms|Dr|Prof|St|vs|etc|e\.g|i\.e|approx|No|[A-Z]|г|ул|им|руб|т\.е|т\.к|т\.д)\.$/;

  // feed(everything so far) and end(everything) call say(sentence) once for each new sentence.
  function reader(say) {
    let pos = 0, fence = null;
    const out = (s) => { const t = clean(s); if (sayable(t)) say(t); };
    // The end of the first complete sentence in s, or -1. Held back while a link or code span is still open.
    function cut(s) {
      const re = /[.!?…]+["'”’»)\]*_]*\s+/g;
      let m;
      while ((m = re.exec(s))) {
        const head = s.slice(0, re.lastIndex);
        if (head.trim().length < 12 || ABBREV.test(head.trim()) || /^\s*\d+\.\s+$/.test(head) || open(head)) continue;
        return re.lastIndex;
      }
      return -1;
    }
    function line(s) {
      for (let i; (i = cut(s)) > 0; s = s.slice(i)) out(s.slice(0, i));
      out(s);
    }
    let mid = false;   // part of the current line was already said
    function feed(all, last) {
      for (;;) {
        const nl = all.indexOf("\n", pos);
        if (nl < 0) break;
        const s = all.slice(pos, nl);
        pos = nl + 1;
        const f = !mid && s.match(/^\s*(`{3,}|~{3,})(.*)$/);
        mid = false;
        if (fence) { if (f && f[1][0] === fence[0] && f[1].length >= fence.length && !f[2].trim()) fence = null; continue; }
        if (f) { fence = f[1]; continue; }
        line(s);
      }
      if (fence) return;
      let rest = all.slice(pos);
      if (last) { pos = all.length; if (!/^\s*(`{3,}|~{3,})/.test(rest)) line(rest); return; }
      if (!mid && /^\s*(?:[`~|]|$)/.test(rest)) return;   // may become a code block or a table: wait for the line
      for (let i; (i = cut(rest)) > 0; rest = all.slice(pos)) { pos += i; mid = true; out(rest.slice(0, i)); }
    }
    return { feed: (all) => feed(all, false), end: (all) => feed(all, true) };
  }
  return { clean, reader };
})();

if (typeof module !== "undefined") module.exports = SpeechText;
