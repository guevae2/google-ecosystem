/** Safe DOM node helpers (textContent-only construction; zero unsafe HTML injection sinks). */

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

export function badge(text: string, tone: "neutral" | "success" | "warn" | "danger" = "neutral"): HTMLElement {
  return el("span", { className: `badge badge-${tone}`, text });
}
