// Runs inside the page under test and returns what a person could see and use on screen.
//
// The page is hostile: everything here is data to be checked by the caller, never trusted.
// This is one expression, which Playwright evaluates and whose value it returns.
(() => {
  const MAX_SCAN = 20000; // elements looked at, so a huge page cannot stall the tester
  const MAX_RAW = 1000; // entries sent back; the caller lists far fewer
  const MAX_TEXT = 400; // characters of any string sent back; the caller cuts them shorter
  const TEXT_BLOCK = 120;

  const INTERACTIVE = [
    "a[href]", "button", "input:not([type=hidden])", "select", "textarea",
    "[role=button]", "[role=link]", "[role=checkbox]", "[role=radio]", "[role=tab]",
    "[role=menuitem]", "[role=switch]", "[role=option]",
  ].join(",");
  // A block a person can type into, whatever role it claims. The attribute alone is not
  // enough: a value such as "foo" is invalid, and the block is then not editable.
  const EDITABLE = "[contenteditable]";
  const isEditable = (el) => el.matches(EDITABLE) && el.isContentEditable === true;
  const TEXT = "h1,h2,h3,h4,h5,h6,p,td,th";
  const SELECTOR = INTERACTIVE + "," + EDITABLE + ",[tabindex]," + TEXT + ",iframe,frame";
  // Elements that join the tab order only because of tabindex="0" or more.
  const isInteractive = (el) =>
    el.matches(INTERACTIVE) || isEditable(el) ||
    (el.hasAttribute("tabindex") && el.tabIndex >= 0);
  const EXPLICIT_ROLES = new Set([
    "button", "link", "checkbox", "radio", "tab", "menuitem", "switch", "option",
  ]);
  const FIELD_ROLES = new Set([
    "checkbox", "radio", "switch", "textbox", "searchbox", "combobox", "slider",
  ]);
  const BUTTON_INPUTS = new Set(["button", "submit", "reset", "image"]);

  // The screen is the visual viewport. The screenshot shows it. Every position sent back
  // counts from its top left corner, in the screen's CSS pixels. getBoundingClientRect and
  // elementFromPoint count from the layout viewport instead. On a phone the two differ in two
  // ways. Chromium widens the layout viewport to a page wider than the screen. A scroll then
  // moves the screen within it before the page scrolls. A page with no viewport tag is laid
  // out 980 CSS pixels wide and zoomed out to fit a screen 412 wide. So each box is moved by
  // the visual viewport's offset and scaled by its zoom.
  const view = window.visualViewport;
  const finite = (n) => typeof n === "number" && Number.isFinite(n);
  const scale = view && finite(view.scale) && view.scale > 0 ? view.scale : 1;
  const offsetX = view && finite(view.offsetLeft) ? view.offsetLeft : 0;
  const offsetY = view && finite(view.offsetTop) ? view.offsetTop : 0;
  const width = view && finite(view.width) ? Math.round(view.width * scale) : window.innerWidth;
  const height = view && finite(view.height) ? Math.round(view.height * scale) : window.innerHeight;
  const onScreen = (r) => {
    const left = (r.left - offsetX) * scale;
    const top = (r.top - offsetY) * scale;
    const w = r.width * scale;
    const h = r.height * scale;
    return { left, top, right: left + w, bottom: top + h, width: w, height: h };
  };

  const squash = (text, max) =>
    String(text == null ? "" : text).replace(/\s+/g, " ").trim().slice(0, max);
  const textOf = (el) => squash(el.innerText !== undefined ? el.innerText : el.textContent, MAX_TEXT);

  const visible = (el, r) => {
    if (!(r.width > 0 && r.height > 0)) return false;
    if (r.right <= 0 || r.bottom <= 0 || r.left >= width || r.top >= height) return false;
    if (typeof el.checkVisibility === "function") {
      return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    }
    const style = getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && style.opacity !== "0";
  };

  const inputType = (el) => (el.getAttribute("type") || "text").toLowerCase();

  const implicitRole = (el) => {
    switch (el.localName) {
      case "a": return "link";
      case "button": return "button";
      case "select": return "combobox";
      case "textarea": return "textbox";
      case "h1": case "h2": case "h3": case "h4": case "h5": case "h6": return "heading";
      case "p": return "paragraph";
      case "td": case "th": return "cell";
      case "input": {
        const type = inputType(el);
        if (BUTTON_INPUTS.has(type)) return "button";
        if (type === "checkbox" || type === "radio") return type;
        if (type === "range") return "slider";
        if (type === "search") return "searchbox";
        return "textbox";
      }
      default: return "generic";
    }
  };

  const interactiveRole = (el) => {
    if (isEditable(el)) return "textbox";
    const first = (el.getAttribute("role") || "").trim().toLowerCase().split(/\s+/)[0];
    if (EXPLICIT_ROLES.has(first)) return first;
    const role = implicitRole(el);
    return role === "heading" || role === "paragraph" || role === "cell" ? "generic" : role;
  };

  const kindOf = (role) => {
    if (role === "link") return "link";
    if (FIELD_ROLES.has(role)) return "field";
    return "button";
  };

  const byIds = (el) => {
    const ids = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
    const root = el.getRootNode();
    const parts = [];
    for (const id of ids.slice(0, 10)) {
      const target = root.getElementById ? root.getElementById(id) : null;
      if (target) parts.push(textOf(target));
    }
    return squash(parts.join(" "), MAX_TEXT);
  };

  const byLabel = (el) => {
    if (!el.labels) return "";
    return squash(Array.from(el.labels).slice(0, 5).map(textOf).join(" "), MAX_TEXT);
  };

  // A link or button holding only pictures is named by their alt text.
  const imageAlts = (el) =>
    squash(
      Array.from(el.querySelectorAll("img[alt]")).slice(0, 5).map((i) => i.getAttribute("alt")).join(" "),
      MAX_TEXT,
    );

  const nameOf = (el) => {
    const attr = (name) => squash(el.getAttribute(name), MAX_TEXT);
    let own = "";
    if (el.localName === "input" && BUTTON_INPUTS.has(inputType(el)) && inputType(el) !== "image") {
      own = squash(el.value, MAX_TEXT);
    } else if (el.localName !== "input" && el.localName !== "textarea" && !isEditable(el)) {
      own = textOf(el) || imageAlts(el);
    }
    return (
      byIds(el) || attr("aria-label") || byLabel(el) || attr("alt") || attr("title") ||
      own || attr("placeholder")
    );
  };

  const valueOf = (el, role) => {
    const checked = (el.getAttribute("aria-checked") || "").toLowerCase();
    if (el.localName === "input") {
      const type = inputType(el);
      if (type === "password" || type === "file" || BUTTON_INPUTS.has(type)) return "";
      if (type === "checkbox" || type === "radio") return el.checked ? "checked" : "unchecked";
      return squash(el.value, MAX_TEXT);
    }
    if (el.localName === "textarea") return squash(el.value, MAX_TEXT);
    if (isEditable(el)) return textOf(el);
    if (el.localName === "select") {
      return squash(Array.from(el.selectedOptions).map((o) => o.text).join(", "), MAX_TEXT);
    }
    if ((role === "checkbox" || role === "radio" || role === "switch") && checked) {
      return checked === "true" ? "checked" : "unchecked";
    }
    return "";
  };

  // The parent in the flattened tree: a shadow root's host counts as its parent.
  const parentOf = (node) => node.parentElement || (node.getRootNode && node.getRootNode().host) || null;

  const isInert = (el) => {
    for (let n = el; n; n = parentOf(n)) {
      if (n.inert === true || n.hasAttribute("inert")) return true;
    }
    return false;
  };

  // The body's overflow belongs to the viewport, not the body, unless the root element sets
  // its own; the body then clips nothing, however short it is, as when all it holds floats.
  const rootStyle = getComputedStyle(document.documentElement);
  const bodyClips = rootStyle.overflowX !== "visible" || rootStyle.overflowY !== "visible";

  // True when an ancestor with overflow other than visible leaves nothing of `r` showing,
  // as a collapsed accordion with max-height 0 does. Fixed elements escape their ancestors,
  // and absolute ones escape any ancestor above their containing block.
  const clippedAway = (el, r) => {
    let position = getComputedStyle(el).position;
    if (position === "fixed") return false;
    let escaping = position === "absolute";
    for (let a = parentOf(el); a && a !== document.documentElement; a = parentOf(a)) {
      const style = getComputedStyle(a);
      if (escaping && style.position === "static") continue;
      const clips = a !== document.body || bodyClips;
      if (clips && (style.overflowX !== "visible" || style.overflowY !== "visible")) {
        const b = a.getBoundingClientRect();
        if (
          Math.min(r.right, b.right) <= Math.max(r.left, b.left) ||
          Math.min(r.bottom, b.bottom) <= Math.max(r.top, b.top)
        ) return true;
      }
      escaping = style.position === "absolute";
      if (style.position === "fixed") return false;
    }
    return false;
  };

  // Hit tests made, each a call to elementFromPoint; a page of deep shadow roots needs
  // several for one element. The caller lists 150 elements at most.
  const MAX_HIT_TESTS = 400;
  let hitTests = 0;
  const hitTest = (root, x, y) => {
    hitTests += 1;
    return root.elementFromPoint(x, y);
  };

  // Is the element, or something inside it, what a tap at its centre would hit? A tap on
  // the element's own label reaches it too, as with a check box hidden under a styled label.
  // `r` is the element's box on the screen. Its centre is floored, as screen.py floors the
  // centre it taps. The hit test moves that point back into the layout viewport. Once the hit
  // tests are spent, no element is called covered.
  const isCovered = (el, r) => {
    if (hitTests >= MAX_HIT_TESTS) return false;
    const x = Math.min(width - 1, Math.max(0, Math.floor((Math.max(r.left, 0) + Math.min(r.right, width)) / 2)));
    const y = Math.min(height - 1, Math.max(0, Math.floor((Math.max(r.top, 0) + Math.min(r.bottom, height)) / 2)));
    const layoutX = x / scale + offsetX;
    const layoutY = y / scale + offsetY;
    let hit = hitTest(document, layoutX, layoutY);
    while (hit && hit.shadowRoot) {
      if (hitTests >= MAX_HIT_TESTS) return false; // spent part of the way down: not known
      const inner = hitTest(hit.shadowRoot, layoutX, layoutY);
      if (!inner || inner === hit) break;
      hit = inner;
    }
    if (!hit) return false;
    for (let n = hit; n; n = parentOf(n)) {
      if (n === el) return false;
      if (n.localName === "label" && n.control === el) return false;
    }
    return true;
  };

  const entries = [];
  let total = 0;
  let frames = 0;
  let scanned = 0;
  let scannedAll = true;

  const visit = (root) => {
    for (const el of root.querySelectorAll("*")) {
      if (scanned++ >= MAX_SCAN) {
        scannedAll = false;
        return false;
      }
      if (el.shadowRoot && visit(el.shadowRoot) === false) return false;
      if (!el.matches(SELECTOR)) continue;
      const frame = el.localName === "iframe" || el.localName === "frame";
      if (!frame && !isInteractive(el) && !el.matches(TEXT)) continue;
      const r = el.getBoundingClientRect();
      const box = onScreen(r);
      if (!visible(el, box)) continue;
      if (isInert(el) || clippedAway(el, r)) continue;
      if (frame) {
        frames += 1;
        continue;
      }
      let entry;
      if (isInteractive(el)) {
        const role = interactiveRole(el);
        entry = {
          kind: kindOf(role), role, name: nameOf(el), value: valueOf(el, role),
          x: box.left, y: box.top, w: box.width, h: box.height,
          disabled: el.matches(":disabled") || el.getAttribute("aria-disabled") === "true",
          readonly: el.readOnly === true || el.getAttribute("aria-readonly") === "true",
        };
      } else {
        const text = textOf(el).slice(0, TEXT_BLOCK);
        if (!text) continue;
        entry = {
          kind: "text", role: implicitRole(el), name: text, value: "",
          x: box.left, y: box.top, w: box.width, h: box.height,
        };
      }
      total += 1;
      if (entries.length < MAX_RAW) {
        entry.covered = isCovered(el, box);
        entry.disabled = entry.disabled === true;
        entry.readonly = entry.readonly === true;
        entries.push(entry);
      }
    }
    return true;
  };

  visit(document);
  return {
    // The address of the document read, so that Footfall can tell which page this was.
    href: String(location.href),
    title: squash(document.title, MAX_TEXT),
    // Chromium takes a tap's point in the page's CSS pixels. tools.py divides it by the zoom.
    width, height, scale, total, scanned_all: scannedAll, frames, entries,
  };
})()
