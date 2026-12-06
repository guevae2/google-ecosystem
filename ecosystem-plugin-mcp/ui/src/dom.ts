/** Safe DOM node & SVG helpers (textContent + createElementNS only; zero unsafe HTML sinks). */

import type { BadgeTone, IconName } from "./types";

const SVG_NS = "http://www.w3.org/2000/svg";

export function clearEl(node: Element): void {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  opts?: {
    className?: string;
    text?: string;
    attrs?: Record<string, string>;
    children?: Array<Node | string | null | undefined>;
    onClick?: (ev: MouseEvent) => void;
  },
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (opts?.className) {
    node.className = opts.className;
  }
  if (opts?.text !== undefined) {
    node.textContent = opts.text;
  }
  if (opts?.attrs) {
    for (const [k, v] of Object.entries(opts.attrs)) {
      node.setAttribute(k, v);
    }
  }
  if (opts?.onClick) {
    const handler = opts.onClick;
    node.addEventListener("click", (ev) => handler(ev as MouseEvent));
  }
  if (opts?.children) {
    for (const child of opts.children) {
      if (child === null || child === undefined) continue;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
  }
  return node;
}

function svgPart(tag: string, attrs: Record<string, string>): SVGElement {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, v);
  }
  return node;
}

const ICON_PATHS: Record<IconName, Array<[string, Record<string, string>]>> = {
  sync: [
    ["path", { d: "M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" }],
    ["path", { d: "M3 3v5h5" }],
    ["path", { d: "M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" }],
    ["path", { d: "M16 16h5v5" }],
  ],
  refresh: [
    ["path", { d: "M21 12a9 9 0 1 1-2.64-6.36" }],
    ["path", { d: "M21 3v6h-6" }],
  ],
  projects: [
    ["rect", { x: "3", y: "3", width: "7", height: "7", rx: "1.5" }],
    ["rect", { x: "14", y: "3", width: "7", height: "7", rx: "1.5" }],
    ["rect", { x: "3", y: "14", width: "7", height: "7", rx: "1.5" }],
    ["rect", { x: "14", y: "14", width: "7", height: "7", rx: "1.5" }],
  ],
  inbox: [
    ["polyline", { points: "22 12 16 12 14 15 10 15 8 12 2 12" }],
    ["path", { d: "M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" }],
  ],
  research: [
    ["circle", { cx: "11", cy: "11", r: "7" }],
    ["path", { d: "m20 20-3.5-3.5" }],
  ],
  builds: [
    ["circle", { cx: "18", cy: "18", r: "3" }],
    ["circle", { cx: "6", cy: "6", r: "3" }],
    ["path", { d: "M13 6h3a2 2 0 0 1 2 2v7" }],
    ["path", { d: "M6 9v12" }],
  ],
  settings: [
    ["circle", { cx: "12", cy: "12", r: "3" }],
    ["path", { d: "M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" }],
  ],
  check: [["polyline", { points: "20 6 9 17 4 12" }]],
  warn: [
    ["path", { d: "m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" }],
    ["path", { d: "M12 9v4" }],
    ["path", { d: "M12 17h.01" }],
  ],
  alert: [
    ["circle", { cx: "12", cy: "12", r: "10" }],
    ["path", { d: "M12 8v4" }],
    ["path", { d: "M12 16h.01" }],
  ],
  file: [
    ["path", { d: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" }],
    ["polyline", { points: "14 2 14 8 20 8" }],
  ],
  chat: [
    ["path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" }],
  ],
  copy: [
    ["rect", { x: "9", y: "9", width: "13", height: "13", rx: "2" }],
    ["path", { d: "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" }],
  ],
  terminal: [
    ["polyline", { points: "4 17 10 11 4 5" }],
    ["line", { x1: "12", y1: "19", x2: "20", y2: "19" }],
  ],
  chevron: [["polyline", { points: "9 18 15 12 9 6" }]],
  close: [
    ["line", { x1: "18", y1: "6", x2: "6", y2: "18" }],
    ["line", { x1: "6", y1: "6", x2: "18", y2: "18" }],
  ],
  spark: [
    ["path", { d: "m12 3 1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z" }],
  ],
};

export function svgIcon(name: IconName, size = 14, className = ""): SVGSVGElement {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.8");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", className ? `ge-icon ${className}` : "ge-icon");
  for (const [tag, attrs] of ICON_PATHS[name]) {
    svg.appendChild(svgPart(tag, attrs));
  }
  return svg;
}

export function badge(
  text: string,
  tone: BadgeTone = "neutral",
  opts?: { pulse?: boolean; mono?: boolean },
): HTMLElement {
  const cls = `badge badge-${tone}${opts?.mono ? " mono" : ""}`;
  return el("span", {
    className: cls,
    children: [
      opts?.pulse ? el("span", { className: `status-dot dot-${tone} pulse` }) : null,
      text,
    ],
  });
}

export function segmentedControl<T extends string>(opts: {
  ariaLabel: string;
  value: T;
  options: Array<{ value: T; label: string }>;
  disabled?: boolean;
  compact?: boolean;
  onChange: (next: T) => void;
}): HTMLElement {
  const group = el("div", {
    className: opts.compact ? "segmented segmented-compact" : "segmented",
    attrs: {
      role: "radiogroup",
      "aria-label": opts.ariaLabel,
    },
  });

  const buttons: HTMLButtonElement[] = [];
  opts.options.forEach((opt, idx) => {
    const active = opt.value === opts.value;
    const btn = el("button", {
      className: active ? "seg-btn active" : "seg-btn",
      text: opt.label,
      attrs: {
        type: "button",
        role: "radio",
        "aria-checked": active ? "true" : "false",
        tabindex: active ? "0" : "-1",
        ...(opts.disabled ? { disabled: "true" } : {}),
      },
      onClick: () => {
        if (!opts.disabled && opt.value !== opts.value) {
          opts.onChange(opt.value);
        }
      },
    }) as HTMLButtonElement;

    btn.addEventListener("keydown", (ev) => {
      if (opts.disabled) return;
      if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft") return;
      ev.preventDefault();
      const delta = ev.key === "ArrowRight" ? 1 : -1;
      const nextIdx = (idx + delta + opts.options.length) % opts.options.length;
      const nextOpt = opts.options[nextIdx];
      buttons[nextIdx]?.focus();
      if (nextOpt && nextOpt.value !== opts.value) {
        opts.onChange(nextOpt.value);
      }
    });

    buttons.push(btn);
    group.appendChild(btn);
  });

  return group;
}

export function emptyState(opts: {
  icon: IconName;
  title: string;
  description: string;
  actionLabel?: string;
  onAction?: () => void;
}): HTMLElement {
  return el("div", {
    className: "empty-state",
    children: [
      el("div", { className: "empty-icon", children: [svgIcon(opts.icon, 22)] }),
      el("div", { className: "empty-title", text: opts.title }),
      el("div", { className: "empty-desc", text: opts.description }),
      opts.actionLabel && opts.onAction
        ? el("button", {
            className: "btn btn-primary",
            text: opts.actionLabel,
            attrs: { type: "button" },
            onClick: opts.onAction,
          })
        : null,
    ],
  });
}
