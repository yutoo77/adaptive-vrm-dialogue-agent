/** A proposal is a sentence to review. Opening its editor is not an approval. */
export function reflectionProse(editor: HTMLTextAreaElement): DocumentFragment {
  const view = document.createDocumentFragment();
  const sentence = document.createElement("p");
  sentence.className = "memory-prose";
  sentence.textContent = editor.value;
  view.append(sentence);
  if (editor.readOnly) return view;
  const edit = document.createElement("details");
  const toggle = document.createElement("summary");
  toggle.textContent = "内容を直す";
  edit.className = "reflection-edit";
  edit.append(toggle, editor);
  edit.addEventListener("toggle", () => {
    sentence.hidden = edit.open;
    if (!edit.open) sentence.textContent = editor.value;
  });
  editor.addEventListener("invalid", () => { edit.open = true; });
  view.append(edit);
  return view;
}
