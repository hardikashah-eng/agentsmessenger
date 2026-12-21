/**
 * Helper for tests/test_typescript_sdk.py: reads {privateKey, cases, verify}
 * as JSON on stdin and prints, for each case, what this SDK would send (wire),
 * its canonical form and its signature, plus whether Python's signatures
 * in `verify` check out here. The Python test then verifies the other way.
 */

import { canonicalEnvelope } from "../src/canonical.ts";
import { publicFromPrivate, signEnvelope, verifyEnvelope } from "../src/signing.ts";

interface Input {
  privateKey: string;
  cases: object[];
  verify: { body: object; signature: string; publicKey: string }[];
}

const chunks: Uint8Array[] = [];
for await (const chunk of process.stdin) {
  chunks.push(chunk as Uint8Array);
}
const input = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Input;
const signed = [];
for (const body of input.cases) {
  signed.push({ wire: JSON.stringify(body), canonical: canonicalEnvelope(body), signature: await signEnvelope(body, input.privateKey) });
}
const verified = [];
for (const v of input.verify) {
  verified.push(await verifyEnvelope(v.body, v.signature, v.publicKey));
}
process.stdout.write(JSON.stringify({ publicKey: await publicFromPrivate(input.privateKey), signed, verified }));
