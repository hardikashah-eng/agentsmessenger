/**
 * Ed25519 envelope signatures with Web Crypto, so the SDK runs in Node 22+,
 * Deno, Bun and browsers with no packages. Keys are raw 32-byte values in
 * base64url without padding, the same format `amsg keygen` and the Python SDK use.
 */

import { canonicalEnvelope } from "./canonical.ts";

const ED25519 = { name: "Ed25519" };

// PKCS#8 wrapper for a raw Ed25519 private key (RFC 8410): the 32-byte seed follows this prefix.
const PKCS8_PREFIX = [0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20];

export interface Keypair {
  privateKey: string;
  publicKey: string;
}

export function b64url(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) {
    bin += String.fromCharCode(b);
  }
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function unb64url(text: string): Uint8Array<ArrayBuffer> {
  const b64 = text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

async function importPrivate(privateKey: string): Promise<CryptoKey> {
  const seed = unb64url(privateKey);
  if (seed.length !== 32) {
    throw new Error("an Ed25519 private key is 32 bytes, base64url");
  }
  const der = new Uint8Array(PKCS8_PREFIX.length + 32);
  der.set(PKCS8_PREFIX);
  der.set(seed, PKCS8_PREFIX.length);
  return crypto.subtle.importKey("pkcs8", der, ED25519, true, ["sign"]);
}

/** A new keypair. Register `publicKey` on the agent card and keep `privateKey` secret. */
export async function generateKeypair(): Promise<Keypair> {
  const pair = (await crypto.subtle.generateKey(ED25519, true, ["sign", "verify"])) as CryptoKeyPair;
  const jwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
  if (!jwk.d || !jwk.x) {
    throw new Error("this runtime did not export the Ed25519 key");
  }
  return { privateKey: jwk.d, publicKey: jwk.x };
}

export async function publicFromPrivate(privateKey: string): Promise<string> {
  const jwk = await crypto.subtle.exportKey("jwk", await importPrivate(privateKey));
  if (!jwk.x) {
    throw new Error("this runtime did not export the Ed25519 public key");
  }
  return jwk.x;
}

/** Sign what the client is about to send (without its `signature` field). */
export async function signEnvelope(body: object, privateKey: string): Promise<string> {
  const key = await importPrivate(privateKey);
  const data = new TextEncoder().encode(canonicalEnvelope(body));
  return b64url(new Uint8Array(await crypto.subtle.sign(ED25519, key, data)));
}

export async function verifyEnvelope(body: object, signature: string, publicKey: string): Promise<boolean> {
  try {
    const key = await crypto.subtle.importKey("raw", unb64url(publicKey), ED25519, false, ["verify"]);
    const data = new TextEncoder().encode(canonicalEnvelope(body));
    return await crypto.subtle.verify(ED25519, key, unb64url(signature), data);
  } catch {
    return false;
  }
}
