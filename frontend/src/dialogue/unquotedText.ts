const closing = new Map([["「", "」"], ["『", "』"], ["“", "”"], ['"', '"'], ["`", "`"]]);

/** Keep quoted (including unclosed and nested) examples out of intent shortcuts. */
export function unquotedText(message: string): string {
  const pending: string[] = [];
  let result = "";
  for (const char of message.normalize("NFKC")) {
    const closer = closing.get(char);
    if (pending.at(-1) === char) pending.pop();
    else if (closer) pending.push(closer);
    else if (!pending.length) { result += char; continue; }
    result += " ";
  }
  return result.trim();
}
