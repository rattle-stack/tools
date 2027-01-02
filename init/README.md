# Rattle Init

Create a [Rattle](https://github.com/anthropics/rattle) library, package it
for other developers and check a locked build. Use
[Core libraries](https://github.com/rattle-stack/core/tree/v0.26.0) and
independently versioned packages in the same project.

## Start here

```sh
python3 -m pip install "rattle-init[preview]==0.23.0"
rattle-stack demo
rattle-stack setup telemetry --with frames --with queue
```

Use different new directories for each walkthrough. Run
`rattle-stack demo --out vault` to play the two versions of the game
and inspect all the evidence yourself.

[One-command setup](https://github.com/rattle-stack/tools/blob/main/init/SETUP.md) · [Project exploration](https://github.com/rattle-stack/tools/blob/main/init/EXPLORE.md) · [State machines](https://github.com/rattle-stack/tools/blob/main/init/MACHINE.md) · [Upgrades and rollback](https://github.com/rattle-stack/tools/blob/main/init/UPGRADE.md)

For a read-only connection to a coding assistant, install `rattle-init[mcp]`
and follow the [MCP guide](https://github.com/rattle-stack/tools/blob/main/init/MCP.md).
This optional extra installs the official MCP SDK and both companion readers.

[Compare two releases before you upgrade](https://github.com/rattle-stack/tools/blob/main/init/PREVIEW.md).
Install `rattle-init[preview]` and run `rattle-stack preview --demo` to see
how a caller can lose a guarantee even when the implementation stays identical.

| Command | What it does |
| --- | --- |
| `rattle-stack` | Searches the registry, shows a release and previews or applies a package selection |
| `rattle-init` | Creates a new project with a working example, contracts and the automatic AnTT tactic |
| `rattle-add` | Adds Core or catalog targets to a generated project or prints snippets for a custom one |
| `rattle-pack` | Packages listed source files into a reproducible ZIP and a catalog for other developers |
| `rattle-lock` | Checks project pins and vendored files and shows the selected dependency tree |
| `rattle-check` | Runs a real Bazel build and reports the result, with optional JSON diagnostics |

## Find a library

[Browse the registry](https://rattle-stack.github.io/registry/) · [CLI guide](https://github.com/rattle-stack/tools/blob/main/init/REGISTRY.md) · [Publish a package](https://github.com/rattle-stack/tools/blob/main/init/PUBLISH.md) · [Diagnose setup](https://github.com/rattle-stack/tools/blob/main/init/DOCTOR.md)

```sh
python3 -m pip install "rattle-init==0.23.0"
rattle-stack doctor
rattle-stack search packet
rattle-stack show core-binary
rattle-stack new headers --with core-binary@0.26.0
cd headers
rattle-stack why bytes
rattle-stack add sample-wire@1.0.0 --dry-run
```

Check the publisher and proposed changes, then use `--apply` in place of
`--dry-run`. Run `rattle-stack audit` to compare locked releases with
the registry. It reports withdrawals and changed pins without updating
your project. Use the direct commands below to work without registry access.

## Create a library

Use Python 3.11+ in a virtual environment. The commands below run without
a compiler and need no network access after installation.

```sh
python3 -m pip install "rattle-init==0.23.0"
rattle-init --list
rattle-init packets --with binary --vscode
cd packets
rattle-add --check
rattle-check --dry-run
```

Open `src/lib.rt`. The generated `packet_length` reads a big-endian word
from a byte slice. Its postconditions specify the result for a complete
header and require that a short read preserve the cursor. A zero word is
valid when the success flag is true.

For a project without Core dependencies, run `rattle-init demo`. It creates
a total `identity` function with one named postcondition. Use `--dry-run`
to preview the file list before creating a folder.

## Try an external package

The [sample module](https://github.com/rattle-stack/tools/tree/main/init/examples/sample_data)
exports a three-byte packet reader and an ASCII digit reader. This example
selects only the packet reader. In a fresh directory, download the
[catalog](https://github.com/rattle-stack/tools/releases/download/rattle-init-v0.3.0/catalog.json)
and check its SHA-256.

```sh
curl -fL https://github.com/rattle-stack/tools/releases/download/rattle-init-v0.3.0/catalog.json -o sample.json
echo "8b6090a8629961cabe054a9cb784d7d298bf4f2bec90fe96d2e0fab800125c7b  sample.json" | shasum -a 256 -c -
rattle-add --catalog sample.json --list
rattle-add --catalog sample.json --print wire
rattle-init sender --catalog sample.json --with wire
rattle-lock --project sender --catalog sample.json
```

The generated project depends on `@sample_data//codec/wire:packet_reader`.
It keeps a simple identity function until you supply the application code.
To try the example from CI, use this as `sender/src/lib.rt`.

```rust
use packet_reader::read_u24_be;

#[total]
pub fn frame_size(high: u8, middle: u8, low: u8) -> u32
    ensures size { result ≡ high * 65536 + middle * 256 + low + 3 }
{
    read_u24_be(high, middle, low) + 3
}
```

For a three-byte length of `00 01 02`, the payload is 258 bytes and
the full frame is 261. On a trusted Linux toolchain, run `rattle-check`
in `sender/` to verify the postcondition.

Catalog inspection runs offline. The first build of an HTTPS package
downloads the pinned archive. A project generated from an adjacent
local ZIP instead carries a verified copy of the package in `vendor/`.
The [package guide](https://github.com/rattle-stack/tools/blob/main/init/PACKAGES.md)
covers creating your own catalog, local distribution and custom build files.

## Use two packages together

Start a new client with the 16-bit Core reader and add the 24-bit reader
from the reviewed `sample.json` above.

```sh
rattle-init receiver --with binary
rattle-add --project receiver --catalog sample.json --dry-run wire
rattle-add --project receiver --catalog sample.json --apply wire
rattle-lock --project receiver
```

The preview shows the proposed files and dependency changes. Applying it
preserves the Core pin, application source and proofs. The new build has
two direct dependencies. Core's `binary` also needs `bytes`.

```text
//:receiver
  rattlestack_core 0.26.0
    binary  @rattlestack_core//binary:stack_binary
      bytes  @rattlestack_core//bytes:stack_bytes
  sample_data 1.0.0
    wire  @sample_data//codec/wire:packet_reader
```

To exercise both APIs, put the `packet_reader` import from the example
above alongside the existing import in `receiver/src/lib.rt` and append
the `frame_size` function. The [mixed-package walkthrough](https://github.com/rattle-stack/tools/blob/main/init/PACKAGES.md#add-a-second-module)
uses an adjacent ZIP, so the client can travel without its original catalog.

## Lock dependencies

`rattle-lock` prints direct and transitive targets. `rattle-lock --check`
checks the generated Bazel declarations and the contents of any vendored
package without launching Bazel. Repeat `rattle-lock --catalog FILE` with
each module's catalog to compare its pin and reachable exports. The lock stays valid
when a newer package version appears elsewhere.

Commit `rattle.lock`, the generated Bazel files and any `vendor/` sources
and `.gitattributes`. After the first real build, commit Bazel's own
`MODULE.bazel.lock`. To require both locks in CI, run
`rattle-check --locked --json`. Bazel can still download pinned content.
See the [locked build reference](https://github.com/rattle-stack/tools/blob/main/init/CHECK.md#check-locked-dependencies).

## Select libraries

Repeat `--with` at creation time to include multiple examples. For instance,
`rattle-init geometry --with linear --with math` creates two examples.

A new project with `enroll` also selects `passkey`, and one with `botauth` also selects `httpsig`, because these
starters use a type from there. To add one to a project that you have, name both: `rattle-add enroll passkey` or
`rattle-add botauth httpsig`. One with `attest` selects `enroll` and `passkey` for the same reason, and one with `cwt`
selects `ed25519`, because the contract of its starter names the public key from there.

In the same way `p256sign` brings `p256`, `webpush` brings `p256sign` and `p256`, and `p256dh` brings `hkdf`,
`p256sign` and `p256`. `p256ct` is a building block of these. To sign or to agree on a key, take the others.
`weburl` brings `ipaddr`, because its starter calls the one for `ipaddr`.

| Library | What it does | Also builds |
| --- | --- | --- |
| [aead](https://github.com/rattle-stack/core/tree/v0.26.0/aead) | Encrypt and authenticate with ChaCha20-Poly1305 | chacha20, poly1305, tagcmp |
| [aesgcm](https://github.com/rattle-stack/core/tree/v0.26.0/aesgcm) | Encrypt and authenticate with AES-GCM, without tables | shamir, tagcmp |
| [age](https://github.com/rattle-stack/core/tree/v0.26.0/age) | Open and write age files | aead, base64, chacha20, hkdf, hmac, poly1305, sha256, tagcmp, x25519 |
| [agepass](https://github.com/rattle-stack/core/tree/v0.26.0/agepass) | Lock and open age files with a passphrase | aead, age, base64, chacha20, hkdf, hmac, poly1305, scrypt, sha256, tagcmp, x25519 |
| [argon2](https://github.com/rattle-stack/core/tree/v0.26.0/argon2) | Turn a password into a key with Argon2id | blake2b |
| [ascii](https://github.com/rattle-stack/core/tree/v0.26.0/ascii) | Parse decimal and hexadecimal digits with checked decimal accumulation | — |
| [attest](https://github.com/rattle-stack/core/tree/v0.26.0/attest) | Check the registration of a passkey with self attestation | cbor, ed25519, enroll, hmac, json, jws, jwt, numbers, p256, p256ct, p256sign, passkey, sha256, sha512, tagcmp |
| [base32](https://github.com/rattle-stack/core/tree/v0.26.0/base32) | Encode and decode Base32, also as a person types it | — |
| [base64](https://github.com/rattle-stack/core/tree/v0.26.0/base64) | Encode and decode Base64 with a proved round trip | — |
| [binary](https://github.com/rattle-stack/core/tree/v0.26.0/binary) | Read checked 16-bit and 32-bit words in both byte orders | bytes |
| [bits](https://github.com/rattle-stack/core/tree/v0.26.0/bits) | Align addresses and read or write packed bit fields | — |
| [blake2b](https://github.com/rattle-stack/core/tree/v0.26.0/blake2b) | Hash with BLAKE2b, with or without a key | — |
| [blake2s](https://github.com/rattle-stack/core/tree/v0.26.0/blake2s) | Hash with BLAKE2s, with or without a key | — |
| [botauth](https://github.com/rattle-stack/core/tree/v0.26.0/botauth) | Check which bot or agent sent a request, by Web Bot Auth | base64, ed25519, hmac, httpsig, json, jwk, jws, jwt, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [bytes](https://github.com/rattle-stack/core/tree/v0.26.0/bytes) | Encode and decode unsigned words in wire order | — |
| [calendar](https://github.com/rattle-stack/core/tree/v0.26.0/calendar) | Check leap years, month lengths and dates, and count days | — |
| [cbor](https://github.com/rattle-stack/core/tree/v0.26.0/cbor) | Read and write deterministic CBOR | — |
| [chacha20](https://github.com/rattle-stack/core/tree/v0.26.0/chacha20) | Encrypt with the ChaCha20 stream cipher, without authentication | — |
| [checkpoint](https://github.com/rattle-stack/core/tree/v0.26.0/checkpoint) | Check that an entry is in a log with a signed checkpoint | base64, ed25519, hex, merkle, sha256, sha512, tagcmp |
| [checksum](https://github.com/rattle-stack/core/tree/v0.26.0/checksum) | Compute Adler-32, Fletcher-16 and the Internet checksum | — |
| [codeflow](https://github.com/rattle-stack/core/tree/v0.26.0/codeflow) | Check redirect URIs and PKCE in an OAuth authorization server | ed25519, hex, hmac, ipaddr, jws, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp, weburl |
| [cose](https://github.com/rattle-stack/core/tree/v0.26.0/cose) | Check and make signed CBOR messages in the form COSE_Sign1 | cbor, ed25519, hmac, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [crc](https://github.com/rattle-stack/core/tree/v0.26.0/crc) | Compute CRC-32 and CRC-16/CCITT-FALSE, whole or in pieces | — |
| [cwt](https://github.com/rattle-stack/core/tree/v0.26.0/cwt) | Check and make CBOR Web Tokens with Ed25519 or ES256 | cbor, cose, ed25519, hmac, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [digest](https://github.com/rattle-stack/core/tree/v0.26.0/digest) | Check and write the HTTP fields Content-Digest and Repr-Digest | base64, sha256, sha512 |
| [dpop](https://github.com/rattle-stack/core/tree/v0.26.0/dpop) | Check DPoP proofs, so that a stolen access token is not enough | ed25519, hex, hmac, ipaddr, json, jwk, jws, jwt, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp, weburl |
| [ed25519](https://github.com/rattle-stack/core/tree/v0.26.0/ed25519) | Sign messages and check signatures with Ed25519 | sha512 |
| [enroll](https://github.com/rattle-stack/core/tree/v0.26.0/enroll) | Check the registration of a passkey on the server | ed25519, hmac, json, jws, jwt, numbers, p256, p256ct, p256sign, passkey, sha256, sha512, tagcmp |
| [frames](https://github.com/rattle-stack/core/tree/v0.26.0/frames) | Read length-prefixed messages and report split or oversized frames | binary, bytes |
| [hex](https://github.com/rattle-stack/core/tree/v0.26.0/hex) | Encode and decode hexadecimal with a proved round trip | — |
| [hkdf](https://github.com/rattle-stack/core/tree/v0.26.0/hkdf) | Derive keys with HKDF-SHA-256 | hmac, sha256, tagcmp |
| [hkdf512](https://github.com/rattle-stack/core/tree/v0.26.0/hkdf512) | Derive keys with HKDF-SHA-512 and HKDF-SHA-384 | hmac512, sha512, tagcmp |
| [hmac](https://github.com/rattle-stack/core/tree/v0.26.0/hmac) | Make and check HMAC-SHA-256 tags | sha256, tagcmp |
| [hmac512](https://github.com/rattle-stack/core/tree/v0.26.0/hmac512) | Make and check HMAC-SHA-512 and HMAC-SHA-384 tags | sha512, tagcmp |
| [hpke](https://github.com/rattle-stack/core/tree/v0.26.0/hpke) | Encrypt to a public key with HPKE | aead, chacha20, hkdf, hmac, poly1305, sha256, tagcmp, x25519 |
| [hpkep256](https://github.com/rattle-stack/core/tree/v0.26.0/hpkep256) | Encrypt to a public key with HPKE and P-256 | aead, aesgcm, chacha20, hkdf, hmac, hpke, numbers, p256, p256ct, p256dh, p256sign, poly1305, sha256, shamir, tagcmp, x25519 |
| [httpsig](https://github.com/rattle-stack/core/tree/v0.26.0/httpsig) | Check and make HTTP Message Signatures with Ed25519 | base64, ed25519, sha512 |
| [inverse](https://github.com/rattle-stack/core/tree/v0.26.0/inverse) | Find a modular inverse, or learn that there is none | numbers |
| [ipaddr](https://github.com/rattle-stack/core/tree/v0.26.0/ipaddr) | Read and write IP addresses, and tell which are globally reachable | hex |
| [json](https://github.com/rattle-stack/core/tree/v0.26.0/json) | Read JSON strictly, without copying it | — |
| [jwk](https://github.com/rattle-stack/core/tree/v0.26.0/jwk) | Find an Ed25519 or P-256 public key in a JSON Web Key Set | ed25519, hmac, json, jws, jwt, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [jws](https://github.com/rattle-stack/core/tree/v0.26.0/jws) | Make and check signed tokens in the compact form of JWS | ed25519, hmac, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [jwt](https://github.com/rattle-stack/core/tree/v0.26.0/jwt) | Check JSON Web Tokens: signature, header, dates, issuer and audience | ed25519, hmac, json, jws, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [linear](https://github.com/rattle-stack/core/tree/v0.26.0/linear) | Compute vector products, squared lengths and unit directions | math |
| [localgate](https://github.com/rattle-stack/core/tree/v0.26.0/localgate) | Decide whether a request from a browser may reach a local server | — |
| [math](https://github.com/rattle-stack/core/tree/v0.26.0/math) | Compute reciprocal square roots with explicit floating-point rules | — |
| [matrix](https://github.com/rattle-stack/core/tree/v0.26.0/matrix) | Apply and compose 2 by 2 transforms, transpose matrices and find determinants | linear, math |
| [mcpmeta](https://github.com/rattle-stack/core/tree/v0.26.0/mcpmeta) | Find the right authorization server of an MCP server or another OAuth resource | hex, ipaddr, json, weburl |
| [merkle](https://github.com/rattle-stack/core/tree/v0.26.0/merkle) | Check that an entry is in a public log, and that the log only grew | sha256, tagcmp |
| [minisig](https://github.com/rattle-stack/core/tree/v0.26.0/minisig) | Check minisign signatures and sign files | base64, blake2b, ed25519, hmac, scrypt, sha256, sha512, tagcmp |
| [mldsa](https://github.com/rattle-stack/core/tree/v0.26.0/mldsa) | Check post-quantum signatures with ML-DSA | sha3 |
| [mlkem](https://github.com/rattle-stack/core/tree/v0.26.0/mlkem) | Agree on a shared key with ML-KEM-768 | sha3, tagcmp |
| [numbers](https://github.com/rattle-stack/core/tree/v0.26.0/numbers) | Compute gcd and lcm, and import lemmas about them | — |
| [otp](https://github.com/rattle-stack/core/tree/v0.26.0/otp) | Make and check the login codes of authenticator apps | hmac, sha256, tagcmp |
| [p256](https://github.com/rattle-stack/core/tree/v0.26.0/p256) | Check ECDSA P-256 signatures | numbers, sha256 |
| [p256ct](https://github.com/rattle-stack/core/tree/v0.26.0/p256ct) | Multiply points of P-256 by a secret number, a building block for p256dh and p256sign | numbers, p256, sha256 |
| [p256dh](https://github.com/rattle-stack/core/tree/v0.26.0/p256dh) | Agree on a shared secret with P-256 | hmac, numbers, p256, p256ct, p256sign, sha256, tagcmp |
| [p256sign](https://github.com/rattle-stack/core/tree/v0.26.0/p256sign) | Sign with ECDSA P-256, and make the public key of a secret | hmac, numbers, p256, p256ct, sha256, tagcmp |
| [paseto](https://github.com/rattle-stack/core/tree/v0.26.0/paseto) | Make and check PASETO version 4 tokens | blake2b, chacha20, ed25519, hmac, jws, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [passkey](https://github.com/rattle-stack/core/tree/v0.26.0/passkey) | Check a passkey login on the server | ed25519, hmac, json, jws, jwt, numbers, p256, p256ct, p256sign, sha256, sha512, tagcmp |
| [phc](https://github.com/rattle-stack/core/tree/v0.26.0/phc) | Make and check the Argon2id strings of stored passwords | argon2, blake2b, tagcmp |
| [poly1305](https://github.com/rattle-stack/core/tree/v0.26.0/poly1305) | Compute a Poly1305 tag under a one-time key | — |
| [queue](https://github.com/rattle-stack/core/tree/v0.26.0/queue) | Push, pop and inspect bytes in a caller-owned circular queue | — |
| [rle](https://github.com/rattle-stack/core/tree/v0.26.0/rle) | Compress and expand byte runs one byte at a time | — |
| [scrypt](https://github.com/rattle-stack/core/tree/v0.26.0/scrypt) | Turn a password into a key with scrypt or PBKDF2 | hmac, sha256, tagcmp |
| [sha256](https://github.com/rattle-stack/core/tree/v0.26.0/sha256) | Hash with SHA-256, whole or in pieces | — |
| [sha3](https://github.com/rattle-stack/core/tree/v0.26.0/sha3) | Hash with SHA-3, or draw output of any length with SHAKE | — |
| [sha512](https://github.com/rattle-stack/core/tree/v0.26.0/sha512) | Hash with SHA-512 or SHA-384, whole or in pieces | — |
| [shamir](https://github.com/rattle-stack/core/tree/v0.26.0/shamir) | Split a secret into shares, where too few shares say nothing | — |
| [siphash](https://github.com/rattle-stack/core/tree/v0.26.0/siphash) | Hash short keys with SipHash under a secret | — |
| [slip](https://github.com/rattle-stack/core/tree/v0.26.0/slip) | Frame serial messages with SLIP and read them back | — |
| [spans](https://github.com/rattle-stack/core/tree/v0.26.0/spans) | Consume an exact length or preserve the cursor on short input | — |
| [sshsig](https://github.com/rattle-stack/core/tree/v0.26.0/sshsig) | Check and make SSH signatures, as git uses them | base64, ed25519, sha256, sha512 |
| [tagcmp](https://github.com/rattle-stack/core/tree/v0.26.0/tagcmp) | Compare tags without an early exit | — |
| [text](https://github.com/rattle-stack/core/tree/v0.26.0/text) | Search bounded fields, match a prefix or decode one UTF-8 scalar | — |
| [varint](https://github.com/rattle-stack/core/tree/v0.26.0/varint) | Read and write LEB128 variable-length integers | — |
| [webhook](https://github.com/rattle-stack/core/tree/v0.26.0/webhook) | Check signed webhooks from GitHub, Stripe and Standard Webhooks | ascii, base64, hex, hmac, sha256, tagcmp |
| [webpush](https://github.com/rattle-stack/core/tree/v0.26.0/webpush) | Encrypt Web Push notifications, and sign their VAPID tokens | aesgcm, ed25519, hkdf, hmac, json, jws, jwt, numbers, p256, p256ct, p256dh, p256sign, sha256, sha512, shamir, tagcmp |
| [weburl](https://github.com/rattle-stack/core/tree/v0.26.0/weburl) | Read http and https URLs strictly, for servers that fetch what a user gives | hex, ipaddr |
| [x25519](https://github.com/rattle-stack/core/tree/v0.26.0/x25519) | Agree on a shared secret with X25519 | — |
| [xwing](https://github.com/rattle-stack/core/tree/v0.26.0/xwing) | Agree on a shared secret with X25519 and ML-KEM-768 together | mlkem, sha3, tagcmp, x25519 |

The cryptography libraries have not been audited. Read each one's README before you use it.

From inside `packets/`, preview and add another target.

```sh
rattle-add spans --dry-run
rattle-add spans
rattle-add --check --json
```

`rattle-add` updates the root `MODULE.bazel`, `BUILD.bazel` and `rattle.lock` when
changes are needed. It prints imports for you to add to your source.
Repeated selections are harmless. The original source, proofs and README
are left alone. From outside the project, use `rattle-add --project packets spans`.

The first selected target pins the
[Core 0.26.0 source ZIP](https://github.com/rattle-stack/core/releases/tag/v0.26.0)
and its SHA-256 digest in the root module. Bazel downloads the archive
on first use and builds the targets you selected plus their dependencies.
Commit the generated module files and Bazel lock file with your project.
`--check` inspects the local configuration only. `--list --json` reports the
bundled catalog, including versions, labels, dependencies and the checksum.
Use `--version` with any command to check the installed CLI
version. A project that fails `rattle-add --check --json` yields an
`error` field and exit status 2.

### Existing or customized projects

```sh
rattle-add --print binary spans
```

Copy the module pin once into your root module, add the labels to your
library’s `deps` and use the imports you need. Automatic updates require
the generator’s exact build files and a compatible pin. They refuse
customized layouts, different pins and linked files. Inspect the diff
if a write was interrupted, then repeat the command to finish it.

## Check the example on Linux

Use a **trusted** project. Bazel can execute build rules, fetch dependencies
and write outputs. The compiler is a separate installation. Use x86-64
Linux with AVX2, GCC, Bazel 9.3.1, at least 16 GiB of RAM and a built
toolchain, such as the one in the
[Core development container](https://github.com/rattle-stack/core/tree/v0.26.0/.devcontainer).
The proof template follows
[Rattle revision 3237c1496](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56).

Set `RATTLE_HOME` to the absolute directory containing `rattle/MODULE.bazel`
and the executable `rattle/build/rattle`. Run from the project root.

```sh
rattle-check
```

For a custom build, use an explicit label such as
`rattle-check --target //bytes:stack_bytes` in a Core checkout.
The generated README includes the equivalent Bazel command.

### Inspect a proof failure

In a fresh `rattle-init demo` project, change the body of `identity` from
`value` to `0` while keeping its contract. From `demo/` run the following.

```sh
python3 -m pip install rattle-goals rattle-contracts
rattle-contracts list --whole-file --public src/lib.rt
rattle-check --json
```

Expect a failed build and the named goal `returns-clause-preserved`.
Restore `value` and check again. A toolchain error cannot demonstrate
a failed proof. The optional [Rattle Goals](https://pypi.org/project/rattle-goals/)
reader adds diagnostic summaries. [Rattle Contracts](https://pypi.org/project/rattle-contracts/)
lists declarations without invoking the compiler.

JSON goes to stdout and Bazel output to stderr. Use the process exit
status for CI. An empty diagnostic list alone cannot establish success.
See the [command and JSON reference](https://github.com/rattle-stack/tools/blob/main/init/CHECK.md).

## Generated files and safety

The directory, Bazel module and library share one name. Pick lowercase
ASCII letters, digits and underscores, beginning with a letter and ending
with a letter or digit. Paths, reserved words and names that collide
with Core targets are rejected.

| File | Purpose |
| --- | --- |
| `MODULE.bazel` | Declare Rattle and any Core archive pin |
| `BUILD.bazel` | Expose a public library and its direct dependencies |
| `rattle.lock` | Record the precise package pin and reachable targets |
| `vendor/` and `.gitattributes` | Preserve the checked sources of a local ZIP only |
| `src/lib.rt` | Define the examples and their contracts |
| `proofs/Lib.antt` | Select the automatic AnTT tactic |
| `README.md` | Explain how to check the example |
| `.gitignore` | Ignore Bazel output links |
| `AGENTS.md` and `CLAUDE.md` | Tell a coding agent to search the directory before writing a library, and how to check its work |
| `.vscode/tasks.json` | Optional VS Code build task |

Creation and previews refuse existing files, directories and symlinks.
Exit status 0 means generation or preview succeeded. Invalid arguments and
filesystem errors return 2. Partial projects stay in place for inspection.

## Add a VS Code build task

Use `--vscode` at creation time and install the
[Rattle and AnTT extension](https://github.com/rattle-stack/tools/tree/main/vscode).
Open the project in VS Code with `RATTLE_HOME` in its environment.
Run **Tasks: Run Build Task** to invoke Bazel. The `$rattle` matcher
shows locations in **Problems**. The terminal has the build verdict.

## Development and license

From a [Tools checkout](https://github.com/rattle-stack/tools), run
`python3 -m pip install ./init` and `python3 -m unittest discover -s init -v`.
The generator also runs as `python3 init/rattle_init.py demo` with only
the standard library.

[Apache License 2.0](https://github.com/rattle-stack/tools/blob/main/init/LICENSE).
See [NOTICE](https://github.com/rattle-stack/tools/blob/main/init/NOTICE)
for the source of the proof declaration and build layout. Each generated
README credits the guide.

<!-- mcp-name: io.github.rattle-stack/rattlestack -->
