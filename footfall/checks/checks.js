// Runs inside the page under test and measures it without a model.
//
// The page is hostile: everything returned is data for the caller to check, never to trust.
// This is one expression, which Playwright evaluates and whose value it returns.
(() => {
  const MAX_SCAN = 5000; // controls looked at, so a huge page cannot stall the checks
  const MAX_LISTED = 200; // entries returned in each list
  const MAX_TEXT = 200; // characters of any string returned
  const MIN_TARGET = 44; // CSS pixels

  const CONTROLS = [
    "a[href]", "button", "input:not([type=hidden])", "select", "textarea", "summary",
    "[role=button]", "[role=link]", "[role=checkbox]", "[role=radio]", "[role=tab]",
    "[role=menuitem]", "[role=switch]", "[role=option]",
  ].join(",");
  const BUTTON_INPUTS = new Set(["button", "submit", "reset"]);

  const squash = (text) =>
    String(text == null ? "" : text).replace(/\s+/g, " ").trim().slice(0, MAX_TEXT);

  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return false;
    if (typeof el.checkVisibility === "function") {
      return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    }
    const style = getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && style.opacity !== "0";
  };

  const inputType = (el) => (el.getAttribute("type") || "text").toLowerCase();

  const roleOf = (el) => {
    const explicit = (el.getAttribute("role") || "").trim().toLowerCase().split(/\s+/)[0];
    if (explicit) return explicit;
    switch (el.localName) {
      case "a": return "link";
      case "button": return "button";
      case "summary": return "button";
      case "select": return "combobox";
      case "textarea": return "textbox";
      case "input": {
        const type = inputType(el);
        if (BUTTON_INPUTS.has(type) || type === "image") return "button";
        if (type === "checkbox" || type === "radio") return type;
        if (type === "range") return "slider";
        return "textbox";
      }
      default: return "generic";
    }
  };

  const byIds = (el) => {
    const ids = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
    const root = el.getRootNode();
    return squash(
      ids.slice(0, 10).map((id) => {
        const target = root.getElementById ? root.getElementById(id) : null;
        return target ? target.textContent : "";
      }).join(" "),
    );
  };

  const byLabels = (el) =>
    el.labels ? squash(Array.from(el.labels).slice(0, 5).map((l) => l.textContent).join(" ")) : "";

  // A control holding only pictures is named by their alt text, an svg's title or its label.
  const byContent = (el) => {
    const text = squash(el.innerText !== undefined ? el.innerText : el.textContent);
    if (text) return text;
    const parts = [];
    for (const img of Array.from(el.querySelectorAll("img[alt]")).slice(0, 5)) {
      parts.push(img.getAttribute("alt"));
    }
    for (const svg of Array.from(el.querySelectorAll("svg")).slice(0, 5)) {
      parts.push(svg.getAttribute("aria-label"));
      const title = svg.querySelector("title");
      if (title) parts.push(title.textContent);
    }
    return squash(parts.join(" "));
  };

  const nameOf = (el) => {
    const attr = (name) => squash(el.getAttribute(name));
    let own = "";
    if (el.localName === "input") {
      // A submit or reset button with no value has the label the browser gives it.
      const type = inputType(el);
      if (BUTTON_INPUTS.has(type)) {
        own = squash(el.value) || (type === "submit" ? "Submit" : type === "reset" ? "Reset" : "");
      }
    } else if (el.localName !== "textarea" && el.localName !== "select") {
      own = byContent(el);
    }
    return (
      byIds(el) || attr("aria-label") || byLabels(el) || attr("alt") || attr("title") ||
      own || attr("placeholder")
    );
  };

  // A link inside a sentence is exempt from the target size (WCAG 2.5.8): an inline link
  // whose parent has text of its own.
  const inSentence = (el) =>
    el.localName === "a" && getComputedStyle(el).display === "inline" &&
    el.parentElement !== null &&
    Array.from(el.parentElement.childNodes).some(
      (n) => n.nodeType === Node.TEXT_NODE && n.textContent.trim() !== "",
    );

  const root = document.documentElement;
  const unnamed = [];
  const small = [];
  for (const el of Array.from(document.querySelectorAll(CONTROLS)).slice(0, MAX_SCAN)) {
    if (!visible(el)) continue;
    const role = roleOf(el);
    const name = nameOf(el);
    if (!name && unnamed.length < MAX_LISTED) {
      unnamed.push({ role: squash(role), tag: squash(el.localName) });
    }
    const r = el.getBoundingClientRect();
    if (
      (r.width < MIN_TARGET || r.height < MIN_TARGET) && small.length < MAX_LISTED &&
      !inSentence(el)
    ) {
      small.push({
        role: squash(role), name, width: Math.round(r.width), height: Math.round(r.height),
      });
    }
  }
  // The page owns this realm, so the caller reads a string and checks its size and shape.
  return JSON.stringify({
    scrollWidth: root.scrollWidth,
    clientWidth: root.clientWidth,
    unnamed,
    small,
  });
})()
