/** Keep all controls in their original DOM order (and preserve focus on modal return). */
export function wireRoomTools(root: HTMLElement, signal: AbortSignal) {
  const menu = root.querySelector<HTMLButtonElement>("#room-menu")!;
  const tools = menu.parentElement!;

  // Opening the keyboard or enabling Send can slide a different tool under the
  // pointer. Only show its hover hint after an intentional move. Keyboard focus
  // and touch inspection don't depend on mouse position.
  const form = root.querySelector("#dialogue-form");
  let pointed: Element | null = null;
  function point(at: Element | null) {
    if (pointed === at) return;
    pointed?.removeAttribute("data-pointed");
    pointed = at;
    pointed?.setAttribute("data-pointed", "");
  }
  form?.addEventListener("pointermove", event => {
    if (event instanceof PointerEvent && event.pointerType === "mouse" && event.target instanceof Element) {
      point(event.target.closest("[data-room-hint]"));
    }
  }, { signal });
  for (const name of ["pointerleave", "click", "keydown", "input"]) {
    form?.addEventListener(name, () => point(null), { signal });
  }
  function expand(open: boolean) {
    tools.toggleAttribute("data-expanded", open);
    menu.setAttribute("aria-expanded", String(open));
  }
  menu.addEventListener("click", () => expand(!tools.hasAttribute("data-expanded")), { signal });
  document.addEventListener("pointerdown", event => {
    if (event.target instanceof Element && !event.target.closest("dialog") && !tools.contains(event.target)) expand(false);
  }, { signal });
  tools.addEventListener("keydown", event => {
    if (event.key === "Escape" && tools.hasAttribute("data-expanded")) {
      event.stopPropagation();
      expand(false);
      menu.focus();
    }
  }, { signal });

  // Long-press on an icon is inspection, not activation. Cancel its *own* click
  // even if a native context menu would normally appear over it.
  let timer: number | undefined;
  let held: HTMLElement | null = null;
  const hint = document.createElement("div");
  hint.className = "press-hint";
  hint.setAttribute("aria-hidden", "true");
  hint.popover = "manual";
  const clear = () => {
    hint.remove();
    window.clearTimeout(timer);
    held?.removeAttribute("data-inspected");
    held = null;
  };
  signal.addEventListener("abort", clear, { once: true });
  const capture = { signal, capture: true };
  root.addEventListener("pointerdown", event => {
    clear();
    if (event.pointerType === "mouse" || !event.isPrimary || !(event.target instanceof Element)) return;
    const button = event.target.closest<HTMLButtonElement>("button[aria-label]");
    if (!button || button.disabled || !button.querySelector("svg")) return;
    timer = window.setTimeout(() => {
      if (!button.isConnected || !button.getClientRects().length) return;
      held = button;
      button.setAttribute("data-inspected", "");
      hint.textContent = button.getAttribute("aria-label");
      (button.closest("dialog") ?? root).append(hint);
      hint.showPopover();
      const rect = button.getBoundingClientRect();
      const left = rect.left + (rect.width - hint.offsetWidth) / 2;
      hint.style.left = Math.max(6, Math.min(left, innerWidth - 6 - hint.offsetWidth)) + "px";
      hint.style.top = (rect.top > hint.offsetHeight + 12 ? rect.top - hint.offsetHeight - 6 : rect.bottom + 6) + "px";
    }, 450);
  }, capture);
  root.addEventListener("contextmenu", event => {
    if (held?.contains(event.target as Node)) event.preventDefault();
  }, capture);
  document.addEventListener("pointerup", () => {
    window.clearTimeout(timer);
    if (held) timer = window.setTimeout(clear, 1200);
  }, capture);
  document.addEventListener("pointercancel", clear, capture);
  root.addEventListener("click", event => {
    if (held && event.detail > 0 && held.contains(event.target as Node)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, capture);
}
