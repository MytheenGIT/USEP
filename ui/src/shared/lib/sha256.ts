/** SHA-256 of a typed password, as lowercase hex. The sign-in form sends this digest, never the password itself. */
export async function sha256Hex(text: string): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new Error("Sign-in needs a secure connection (HTTPS or localhost) in this browser.");
  const digest = await subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}
