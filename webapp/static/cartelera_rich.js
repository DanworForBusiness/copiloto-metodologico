/* cartelera_rich.js — cuerpo con FORMATO BÁSICO de los contenidos generales en el lienzo de Cartelera Virtual (solo `edit_mode`).
 *
 * Tres piezas separadas, para no acoplar el contenido a la API del navegador:
 *   1. MODELO (`read`, `fromHtml`, `toHtml`, `plain`, `isPlain`): bloques constreñidos { t: p|ul|ol, align?, runs | items } con marcas b/i/u.
 *      Espejo de `webapp/services/cartelera_rich.py` (mismas reglas, mismo texto plano derivado). Leer el DOM es una LISTA BLANCA: todo lo que
 *      no sea párrafo, lista, salto, negrita/cursiva/subrayado o alineación se ignora (estilos, clases, fuentes, colores, enlaces, imágenes…).
 *   2. COMANDOS (`Commands`): el ÚNICO lugar que usa `document.execCommand` (API obsoleta, aceptada para esta V1). Cambiarla más adelante
 *      no toca ni el modelo ni el servidor.
 *   3. EDITOR (`attach`): barra contextual compartida, estado de formatos activos, selección preservada, pegado interpretado FUERA del DOM
 *      activo (DOMParser → modelo → HTML propio) y bloqueo de soltar contenido externo sobre el texto.
 * Nunca se guarda HTML: el lienzo (`cartelera_canvas.js`) serializa `read(el)` y el servidor valida y deriva `body`. */
(function () {
  "use strict";
  const ALIGNS = ["center", "right", "justify"];
  const MARKS = ["b", "i", "u"];
  const SKIP = new Set(["SCRIPT", "STYLE", "TEMPLATE", "NOSCRIPT", "IFRAME", "OBJECT", "EMBED", "SVG", "MATH", "HEAD", "META", "LINK", "TITLE",
    "IMG", "PICTURE", "VIDEO", "AUDIO", "CANVAS", "INPUT", "TEXTAREA", "SELECT", "BUTTON", "OPTION", "XML"]);
  const BLOCK = new Set(["P", "DIV", "H1", "H2", "H3", "H4", "H5", "H6", "BLOCKQUOTE", "PRE", "SECTION", "ARTICLE", "HEADER", "FOOTER", "ASIDE",
    "MAIN", "NAV", "FIGURE", "FIGCAPTION", "ADDRESS", "DL", "DT", "DD", "TABLE", "THEAD", "TBODY", "TFOOT", "TR", "CENTER", "HR", "FORM",
    "FIELDSET", "DETAILS", "SUMMARY", "LI", "UL", "OL"]);

  // ── 1. MODELO ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
  function alignOf(el) {
    let v = (el.style && el.style.textAlign) || "";
    if (!v) { const c = Array.from(el.classList || []).find(k => /^rt-(center|right|justify)$/.test(k)); if (c) v = c.slice(3); }
    if (!v) v = (el.getAttribute && el.getAttribute("align")) || "";
    v = v.toLowerCase().trim();
    if (v === "end") v = "right";
    return ALIGNS.includes(v) ? v : (v ? "left" : "");                  // "" = sin indicación (hereda); "left" = explícito
  }
  function marksOf(el, inherited) {
    const m = Object.assign({}, inherited), tag = el.tagName;
    if (tag === "B" || tag === "STRONG") m.b = true;
    if (tag === "I" || tag === "EM" || tag === "CITE" || tag === "DFN" || tag === "VAR") m.i = true;
    if (tag === "U" || tag === "INS") m.u = true;
    const st = el.style;
    if (st) {                                                          // solo el SIGNIFICADO de estas tres propiedades; nunca se copian estilos
      const w = st.fontWeight;
      if (w) m.b = w === "bold" || w === "bolder" || (parseInt(w, 10) >= 600);
      if (st.fontStyle) m.i = st.fontStyle === "italic" || st.fontStyle === "oblique";
      if (/underline/.test(st.textDecorationLine || st.textDecoration || "")) m.u = true;
    }
    return m;
  }
  const markKey = r => MARKS.map(k => r[k] ? k : "").join("");
  const isWordListPara = el => /MsoListParagraph/i.test(el.className || "") || /mso-list:\s*l\d/i.test(el.getAttribute("style") || "");
  const isWordIgnore = el => /mso-list:\s*Ignore/i.test(el.getAttribute("style") || "");

  /* DOM (editor o HTML pegado ya parseado fuera del documento) → bloques. `collapse`: espacios como HTML normal (contenido pegado); sin él,
     como el editor (pre-wrap, se respetan). */
  function readNode(root, collapse) {
    const blocks = [];
    let line = null;
    function flush() {
      if (!line) return;
      let runs = line.runs;
      if (runs.length && runs[runs.length - 1].x.endsWith("\n")) {      // salto final = marcador de renglón vacío, no contenido
        runs[runs.length - 1].x = runs[runs.length - 1].x.slice(0, -1);
        if (!runs[runs.length - 1].x) runs.pop();
      }
      if (collapse) {
        if (runs.length) { runs[0].x = runs[0].x.replace(/^[ \t]+/, ""); const l = runs[runs.length - 1]; l.x = l.x.replace(/[ \t]+$/, ""); }
        runs = runs.filter(r => r.x);
      }
      const a = ALIGNS.includes(line.align) ? { align: line.align } : {};
      if (line.kind === "p") blocks.push(Object.assign({ t: "p" }, a, { runs }));
      else if (runs.length) {
        const last = blocks[blocks.length - 1];
        if (last && last.t === line.kind && line.joinList) last.items.push(Object.assign({}, a, { runs }));
        else blocks.push({ t: line.kind, items: [Object.assign({}, a, { runs })] });
      }
      line = null;
    }
    function ensure(ctx) { if (!line) line = { kind: ctx.kind, align: ctx.align, runs: [], joinList: ctx.joinList }; return line; }
    function push(ctx, x, marks) {
      if (!x) return;
      const ln = ensure(ctx), r = { x };
      MARKS.forEach(k => { if (marks[k]) r[k] = true; });
      const last = ln.runs[ln.runs.length - 1];
      if (last && markKey(last) === markKey(r)) last.x += x; else ln.runs.push(r);
    }
    function walk(node, marks, ctx) {
      if (node.nodeType === 3) {
        let x = node.data.replace(/ /g, " ").replace(/\r\n?/g, "\n");
        if (collapse) {
          x = x.replace(/[ \t\n]+/g, " ");
          if (x === " " && (!line || !line.runs.length || /[ \n]$/.test(line.runs[line.runs.length - 1].x))) return;
        }
        push(ctx, x, marks); return;
      }
      if (node.nodeType !== 1 && node.nodeType !== 11) return;
      if (node.nodeType === 11) { Array.from(node.childNodes).forEach(c => walk(c, marks, ctx)); return; }
      const tag = node.tagName.toUpperCase();
      if (SKIP.has(tag) || node.getAttribute("contenteditable") === "false" || node.hidden || isWordIgnore(node)) return;
      if (tag === "BR") { push(ctx, "\n", marks); return; }
      const m = marksOf(node, marks);
      if (tag === "UL" || tag === "OL") {
        const inList = ctx.kind !== "p";
        flush();
        const kind = inList ? ctx.kind : (tag === "OL" ? "ol" : "ul");   // listas anidadas: se aplanan en la lista que las contiene
        const own = alignOf(node);
        const lctx = { kind, align: own || ctx.align, joinList: true };
        Array.from(node.childNodes).forEach(c => walk(c, m, lctx));
        flush(); return;
      }
      if (tag === "LI") {
        flush();
        const own = alignOf(node);
        const ictx = { kind: ctx.kind === "p" ? "ul" : ctx.kind, align: own || ctx.align, joinList: true };
        ensure(ictx);
        Array.from(node.childNodes).forEach(c => walk(c, m, Object.assign({}, ictx, { inItem: true })));
        flush(); return;
      }
      if (BLOCK.has(tag)) {
        if (ctx.inItem) {                                              // bloque dentro de un ítem (p. ej. <li><p>…</p></li>): mismo ítem
          Array.from(node.childNodes).forEach(c => walk(c, m, ctx)); return;
        }
        flush();
        const own = alignOf(node);
        let bctx = { kind: "p", align: own || ctx.align };
        if (collapse && tag === "P" && isWordListPara(node)) {           // Word/Outlook: listas como párrafos con viñeta «falsa»
          const marker = Array.from(node.querySelectorAll("[style]")).find(isWordIgnore);
          const ordered = marker && /^\s*\(?[0-9a-zA-Z]{1,4}[.)]/.test(marker.textContent || "");
          bctx = { kind: ordered ? "ol" : "ul", align: own || ctx.align, joinList: true };
        }
        const before = blocks.length;
        if (!collapse || tag !== "HR") Array.from(node.childNodes).forEach(c => walk(c, m, bctx));
        // <p></p> del editor = renglón vacío (pero no si solo envolvía otra estructura, p. ej. la lista que Chrome anida en un <p>)
        if (!collapse && !line && blocks.length === before && (tag === "P" || tag === "DIV")) ensure(bctx);
        flush(); return;
      }
      if ((tag === "TD" || tag === "TH") && line && line.runs.length) push(ctx, " ", marks);
      Array.from(node.childNodes).forEach(c => walk(c, m, ctx));      // en línea desconocido (a, span, font…): solo su texto y marcas
    }
    walk(root, {}, { kind: "p", align: "" });
    flush();
    while (blocks.length && blocks[0].t === "p" && !blocks[0].runs.length) blocks.shift();
    while (blocks.length && blocks[blocks.length - 1].t === "p" && !blocks[blocks.length - 1].runs.length) blocks.pop();
    return blocks;
  }
  // El host del editor: sus hijos (no el host en sí, que es el `div` del cuerpo).
  function read(host) { const frag = document.createDocumentFragment(); Array.from(host.childNodes).forEach(n => frag.appendChild(n.cloneNode(true))); return readNode(frag, false); }
  // HTML externo → bloques, interpretado en un documento INERTE (no ejecuta scripts ni carga recursos; nada toca el DOM activo).
  function fromHtml(html) {
    const doc = new DOMParser().parseFromString(String(html || ""), "text/html");
    return readNode(doc.body || doc.documentElement, true);
  }
  function fromPlain(text) {
    const t = String(text || "").replace(/\r\n?/g, "\n");
    return t.trim() ? t.split("\n").map(l => ({ t: "p", runs: l ? [{ x: l }] : [] })) : [];
  }
  const esc = s => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  function runsHtml(runs) {
    const s = runs.map(r => { let h = esc(r.x).replace(/\n/g, "<br>"); if (r.u) h = "<u>" + h + "</u>"; if (r.i) h = "<em>" + h + "</em>"; if (r.b) h = "<strong>" + h + "</strong>"; return h; }).join("");
    return s || "<br>";
  }
  const cls = e => ALIGNS.includes(e.align) ? ' class="rt-' + e.align + '"' : "";
  // Modelo → HTML con etiquetas y clases FIJAS (mismo resultado que `cartelera_rich.render` del servidor).
  function toHtml(blocks) {
    return (blocks || []).map(b => b.t === "p" ? "<p" + cls(b) + ">" + runsHtml(b.runs) + "</p>"
      : "<" + b.t + ">" + b.items.map(i => "<li" + cls(i) + ">" + runsHtml(i.runs) + "</li>").join("") + "</" + b.t + ">").join("");
  }
  const lineText = runs => runs.map(r => r.x).join("");
  function plain(blocks) {
    const lines = [];
    (blocks || []).forEach(b => {
      if (b.t === "p") lines.push(lineText(b.runs));
      else b.items.forEach((it, n) => lines.push((b.t === "ul" ? "• " : (n + 1) + ". ") + lineText(it.runs)));
    });
    return lines.join("\n").trim();
  }
  const isPlain = blocks => (blocks || []).every(b => b.t === "p" && !b.align && b.runs.every(r => !r.b && !r.i && !r.u));

  // ── 2. COMANDOS (único punto de contacto con execCommand) ──────────────────────────────────────────────────────────────────────
  const Commands = {
    init() { try { document.execCommand("styleWithCSS", false, false); document.execCommand("defaultParagraphSeparator", false, "p"); } catch (e) {} },
    exec(cmd) {
      const map = { bold: "bold", italic: "italic", underline: "underline", left: "justifyLeft", center: "justifyCenter", right: "justifyRight",
                    justify: "justifyFull", ul: "insertUnorderedList", ol: "insertOrderedList" };
      if (cmd === "clear") {                                            // quitar formato: marcas y alineación (las listas se mantienen)
        const sel = document.getSelection();
        if (sel && sel.isCollapsed) Commands.selectBlock(sel);
        document.execCommand("removeFormat", false, null);
        document.execCommand("justifyLeft", false, null);
        return;
      }
      if (map[cmd]) document.execCommand(map[cmd], false, null);
    },
    insertHtml(html) { document.execCommand("insertHTML", false, html); },
    insertText(text) { document.execCommand("insertText", false, text); },
    selectBlock(sel) {                                                  // cursor sin selección: «quitar formato» aplica al párrafo actual
      let n = sel.anchorNode; if (n && n.nodeType === 3) n = n.parentNode;
      const block = n && n.closest && n.closest("p, li, div:not([data-ct-rich])");
      if (block) { const r = document.createRange(); r.selectNodeContents(block); sel.removeAllRanges(); sel.addRange(r); }
    },
    state(host) {
      const q = c => { try { return document.queryCommandState(c); } catch (e) { return false; } };
      const sel = document.getSelection();
      let n = sel && sel.anchorNode; if (n && n.nodeType === 3) n = n.parentNode;
      let align = "left";
      if (n && host.contains(n)) { const a = getComputedStyle(n.nodeType === 1 ? n : host).textAlign; align = a === "center" ? "center" : (a === "right" || a === "end") ? "right" : a === "justify" ? "justify" : "left"; }
      const inList = tag => !!(n && host.contains(n) && n.closest(tag) && host.contains(n.closest(tag)));
      return { bold: q("bold"), italic: q("italic"), underline: q("underline"), left: align === "left", center: align === "center",
               right: align === "right", justify: align === "justify", ul: inList("ul"), ol: inList("ol") };
    },
  };

  // ── 3. EDITOR ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
  let bar = null, active = null, saved = null;
  const inside = (host, node) => !!node && host.contains(node.nodeType === 3 ? node.parentNode : node);
  function getBar() {
    if (bar) return bar;
    bar = document.querySelector("[data-ct-rtbar]");
    if (!bar) return null;
    document.body.appendChild(bar);                                    // fuera de las páginas del lienzo: se posiciona sobre el documento
    bar.addEventListener("mousedown", ev => ev.preventDefault());       // el foco y la selección se quedan en el texto
    bar.addEventListener("click", ev => {
      const btn = ev.target.closest("[data-rt-cmd]");
      if (!btn || !active) return;
      ev.preventDefault();
      restore();
      Commands.exec(btn.dataset.rtCmd);
      active.dispatchEvent(new Event("input", { bubbles: true }));     // execCommand ya lo emite en la mayoría de los casos; idempotente
      sync();
    });
    window.addEventListener("scroll", place, { passive: true });
    window.addEventListener("resize", place);
    document.addEventListener("selectionchange", () => {
      if (!active) return;
      const sel = document.getSelection();
      if (sel && sel.rangeCount && inside(active, sel.anchorNode)) { saved = sel.getRangeAt(0).cloneRange(); sync(); }
    });
    return bar;
  }
  function restore() {                                                   // selección preservada aunque algo la haya movido
    const sel = document.getSelection();
    if (active && saved && !(sel && sel.rangeCount && inside(active, sel.anchorNode))) { active.focus(); sel.removeAllRanges(); sel.addRange(saved); }
  }
  function place() {
    if (!bar || !active || bar.hidden) return;
    const r = active.getBoundingClientRect(), h = bar.offsetHeight, w = bar.offsetWidth, vw = document.documentElement.clientWidth;
    const above = r.top - h - 8 >= 4;
    bar.style.top = (window.scrollY + (above ? r.top - h - 8 : r.bottom + 8)) + "px";
    bar.style.left = (window.scrollX + Math.max(8, Math.min(r.left, vw - w - 8))) + "px";
  }
  function sync() {
    if (!bar || !active) return;
    const s = Commands.state(active);
    bar.querySelectorAll("[data-rt-cmd]").forEach(btn => {
      const on = !!s[btn.dataset.rtCmd];
      btn.classList.toggle("is-on", on);
      if (btn.hasAttribute("aria-pressed")) btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
  function markEmpty(host) { host.classList.toggle("is-empty", !host.textContent.trim() && !host.querySelector("li")); }

  function attach(host, opts) {
    if (host.dataset.rtWired) return;
    host.dataset.rtWired = "1";
    const o = opts || {};
    markEmpty(host);
    host.addEventListener("focus", () => {
      const b = getBar(); if (!b) return;
      active = host; saved = null; b.hidden = false; place(); sync();
    });
    host.addEventListener("blur", () => {
      setTimeout(() => {                                                 // la barra no toma foco (mousedown cancelado); solo se oculta al salir
        if (active === host && document.activeElement !== host) { active = null; saved = null; if (bar) bar.hidden = true; }
      }, 0);
    });
    host.addEventListener("input", () => { markEmpty(host); place(); sync(); if (o.onChange) o.onChange(); });
    host.addEventListener("paste", ev => {
      ev.preventDefault();
      const cd = ev.clipboardData || window.clipboardData;
      const html = cd && cd.getData("text/html"), text = cd ? cd.getData("text/plain") : "";
      const blocks = html ? fromHtml(html) : null;
      if (!blocks || !blocks.length || isPlain(blocks) && blocks.length === 1) {
        Commands.insertText(blocks && blocks.length ? plain(blocks) : text);
        return;
      }
      // Un solo párrafo sin alineación: se inserta en línea (no parte el párrafo actual); si no, como bloques.
      const one = blocks.length === 1 && blocks[0].t === "p" && !blocks[0].align;
      Commands.insertHtml(one ? runsHtml(blocks[0].runs) : toHtml(blocks));
    });
    // Soltar sobre el texto: nunca inserta contenido (ni HTML externo ni texto arrastrado). El arrastre de contenidos del lienzo sigue igual:
    // su manejador del documento recibe el mismo evento y mueve el artículo.
    host.addEventListener("dragover", ev => {
      if (o.isInternalDrag && o.isInternalDrag()) return;
      ev.preventDefault(); if (ev.dataTransfer) ev.dataTransfer.dropEffect = "none";
    });
    host.addEventListener("drop", ev => { ev.preventDefault(); });
  }

  Commands.init();
  window.CtRich = { read, fromHtml, fromPlain, toHtml, plain, isPlain, attach, Commands };
})();
