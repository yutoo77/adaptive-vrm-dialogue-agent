/** Give the hands room without closing the modal (or its live stop controls).
 * A posture is held, so sample it briefly. A staged gesture has a real end. */
export function showMotionPreview(trigger: HTMLButtonElement, label: string, playing?: () => boolean): void {
  const narrow = window.matchMedia("(max-width: 700px)");
  const dialog = trigger.closest("dialog");
  const body = dialog?.querySelector<HTMLElement>(".settings-body, .vision-body");
  if (!dialog?.open || !body || !narrow.matches || dialog.hasAttribute("data-motion-view")) return;
  const scroll = body.scrollTop;
  const bar = document.createElement("div");
  bar.className = "motion-view";
  const title = document.createElement("span");
  title.textContent = label;
  const back = document.createElement("button");
  back.type = "button";
  back.textContent = "調整に戻る";
  bar.append(title, back);
  dialog.prepend(bar);
  dialog.setAttribute("data-motion-view", "");
  back.focus({ preventScroll: true });

  const events = new AbortController();
  const { signal } = events;
  let frame = 0;
  const finish = () => {
    events.abort();
    window.clearTimeout(limit);
    cancelAnimationFrame(frame);
    const restore = document.activeElement === back;
    bar.remove();
    dialog.removeAttribute("data-motion-view");
    if (!dialog.open || !trigger.getClientRects().length) return;
    body.scrollTop = scroll;
    if (restore) trigger.focus({ preventScroll: true });
  };
  const limit = window.setTimeout(finish, playing ? 5000 : 2000);
  back.addEventListener("click", finish, { signal });
  dialog.addEventListener("close", finish, { signal });
  document.addEventListener("visibilitychange", finish, { signal });
  narrow.addEventListener("change", finish, { signal });
  if (playing) {
    const tick = () => {
      if (!playing()) finish();
      else frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
  }
}
