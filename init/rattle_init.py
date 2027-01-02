"""Create a new Bazel Rattle library without invoking a build or installing tools."""

import argparse
import json
from pathlib import Path
import re
import sys
from typing import NamedTuple


__version__ = "0.23.0"


def version_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")


def wants_json(argv) -> bool:
    # Parsing can fail before argparse reaches --json.
    for arg in sys.argv[1:] if argv is None else argv:
        if arg == "--":
            break
        if arg == "--json":
            return True
    return False


class _JSONParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def argument_parser(json_mode, **kwargs):
    # argparse uses the same class for all subparsers.
    parser = _JSONParser if json_mode else argparse.ArgumentParser
    return parser(**kwargs)


# The name must work in Bazel, a Rattle import and generated AnTT modules.
_RESERVED = frozenset("""
    all bazel_tools core platforms rattle std rattlestack_core
    stack_bytes stack_spans stack_math stack_linear stack_binary
    as break const continue crate else ensures enum extern false fn for ghost if
    impl in let loop match mod mut pub requires result return self struct super
    trait true type unsafe use while
    abbrev elim from record unfoldable unfolding where
""".split())

_SOURCE = """#[total]
pub fn identity(value: u16) -> u16
    ensures preserved { result ≡ value }
{
    value
}
"""

_PROOFS = """from RattleGenerated.Prelude use ThisTarget
mod proofs ⦃this_target : ThisTarget⦄ where

pub from Rattle.core.specs.Lemmas.Auto use auto as default_tactic
"""

_GUIDE = (
    "https://github.com/anthropics/rattle/blob/"
    "3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/GUIDE.md"
)


# One reviewed source archive, independently selectable Bazel targets.
# Bump the revision and checksum together after the Core verification run.
CORE_VERSION = "0.26.0"
CORE_SHA256 = "52ae4cf58059af05ae01309cd6bada5796ff25cbf55d0fbdedf6a645a14b79f4"
CORE_URL = (f"https://github.com/rattle-stack/core/releases/download/v{CORE_VERSION}/"
            f"rattlestack-core-{CORE_VERSION}.zip")


class Library(NamedTuple):
    summary: str
    imports: str
    example: str
    uses: tuple[str, ...] = ()
    ghosts: tuple[str, ...] = ()
    # Imports of what the automatic tactic has to know besides, for the contract of the starter.
    rules: tuple[str, ...] = ()


LIBRARIES = {
    "aead": Library(
        "Encrypt and authenticate with ChaCha20-Poly1305",
        "use stack_aead::open;",
        """/// Decrypt a received packet in place, but only if its tag is right. A refused packet stays as it was.
#[total]
pub fn read_packet(key: &[u8; 32], nonce: &[u8; 12], header: &[u8], body: &mut [u8], tag: &[u8; 16]) -> bool
    ensures authentic { result ≡ true → tag.now ≡ aead_spec.tag key.now nonce.now header.now body.old }
    ensures kept { result ≡ false → body.new ≡ body.old }
{
    open(key, nonce, header, body, tag)
}""",
        ("chacha20", "poly1305", "tagcmp"),
        ghosts=("use Rattle.stack_aead.specs as aead_spec",),
    ),
    "aesgcm": Library(
        "Encrypt and authenticate with AES-GCM, without tables",
        "use stack_aesgcm::open_256;",
        """/// Decrypt a received AES-256-GCM record in place, but only if its tag is right. A refused record stays as it was.
#[total]
pub fn read_record(key: &[u8; 32], nonce: &[u8; 12], header: &[u8], body: &mut [u8], tag: &[u8; 16]) -> bool
    ensures authentic {
        result ≡ true → tag.now ≡ aesgcm_spec.tag (aesgcm_spec.AES-256 key.now) nonce.now header.now body.old
    }
    ensures kept { result ≡ false → body.new ≡ body.old }
{
    open_256(key, nonce, header, body, tag)
}""",
        ("shamir", "tagcmp"),
        ghosts=("use Rattle.stack_aesgcm.specs as aesgcm_spec",),
    ),
    "age": Library(
        "Open and write age files",
        "use stack_age::{Header, open_header, parse_identity};",
        """/// Open the header of an age file with the text of one AGE-SECRET-KEY-1 identity.
#[total]
pub fn age_header(identity_text: &[u8], file: &[u8]) -> Option<Header>
    ensures opened {
        (header : AgeHeader) → result ≡ Some header →
            (secret : List ℕ)
                × IsIdentity identity_text.now secret
                × IsHeader secret header.key (take header.size file.now)
    }
{
    let Some(secret) = parse_identity(identity_text) else { return None; };
    open_header(&secret, file)
}""",
        ("aead", "base64", "hkdf", "hmac", "x25519"),
        ghosts=("from Rattle.stack_age.specs.Identity use IsIdentity",
                "from Rattle.stack_age.specs.Header use IsHeader",
                "from Rattle.stack_age.types use header-Header as AgeHeader"),
    ),
    "agepass": Library(
        "Lock and open age files with a passphrase",
        "use stack_agepass::write_header;",
        """/// Lock a file key with a passphrase, as the header of an age file. Zero means that nothing was written.
/// The same passphrase opens what this writes. The key and the salt must be fresh random bytes.
#[total]
pub fn lock_key(
    passphrase: &[u8], file_key: &[u8; 16], salt: &[u8; 16], log_n: u32, memory: &mut [u32], out: &mut [u8],
) -> usize
    ensures opens { 0 < result → IsPassphraseHeader passphrase.now file_key.now log_n (take result out.new) }
    ensures refused { result ≡ 0 → out.new ≡ out.old }
{
    write_header(passphrase, file_key, salt, log_n, memory, out)
}""",
        ("aead", "age", "base64", "chacha20", "hkdf", "hmac", "poly1305", "scrypt", "sha256"),
        ghosts=("from Rattle.stack_agepass.specs.Defs use IsHeader as IsPassphraseHeader",),
    ),
    "argon2": Library(
        "Turn a password into a key with Argon2id",
        "use stack_argon2::argon2id;",
        """/// Derive a 32-byte key from a password. This is only for trying it out: 8 KiB and one pass are the
/// smallest cost that Argon2id allows, and far too cheap for real passwords. RFC 9106 recommends four lanes,
/// with 2 GiB and one pass, or with 64 MiB and three. False means that the password is too long.
#[total]
pub fn trial_key(password: &[u8], salt: &[u8; 16], memory: &mut [u64; 1024], key: &mut [u8; 32]) -> bool
    ensures accepted { result ≡ true ↔ (length password.now ≤ 2 ^ 32 - 1) }
    ensures value { result ≡ true → key.new ≡ argon2_spec.argon2id password.now salt.now [] [] 1 (length key.old) 8 1 }
    ensures refused { result ≡ false → key.new ≡ key.old }
{
    argon2id(password, salt, &[], &[], 8, 1, 1, memory, key)
}""",
        ("blake2b",),
        ghosts=("use Rattle.stack_argon2.specs as argon2_spec",),
    ),
    "ascii": Library(
        "Parse decimal and hexadecimal digits with checked decimal accumulation",
        "use stack_ascii::push_decimal_u32;",
        """/// Consume a digit or preserve the previous length on invalid input or overflow.
#[total]
pub fn extend_length(prefix: u32, byte: u8) -> (u32, bool)
    ensures preserved { result.1 ≡ false → result.0 ≡ prefix }
    ensures exact { result.1 ≡ true → result.0 + 48 ≡ prefix * 10 + byte }
{
    push_decimal_u32(prefix, byte)
}""",
    ),
    "attest": Library(
        "Check the registration of a passkey with self attestation",
        "use stack_attest::verify as verify_attested;",
        """/// Check the registration of a passkey with self attestation: the new key has signed it, with your challenge in it.
/// `challenge` is the random bytes that you sent for this registration. Delete them from your store before this call, so
/// that they count once.
///
/// If the result is Some and nobody has `credential_id` yet, store the registration for the user who started it. Refuse
/// an id that you know. Anyone can sign for the id of another user with a key of their own, and storing that would lock
/// the other user out.
///
/// The sender chooses the format. A server that also takes the format `none`, as the starter `passkey_registration` does,
/// has only what `none` gives. And nothing here says what device made the key. Ed25519 keys of small order are refused,
/// because anyone can sign for them.
#[total]
pub fn attested_registration<'a>(
    rp_id: &[u8], origin: &[u8], challenge: &[u8], client_data: &[u8], attestation_object: &'a [u8],
) -> Option<Registration<'a>>
    ensures signed {
        (found : enroll_types.Registration) → result ≡ Some found
            → (auth_data signature : List ℕ) × passkey_spec.Signed found.key auth_data client_data.now signature
    }
    ensures accepted {
        (found : enroll_types.Registration) → result ≡ Some found
            → (policy : passkey_types.Policy) × (algorithms : enroll_types.Algorithms)
                × (policy.rp_id ≡ rp_id) × (policy.origin ≡ origin) × (policy.user_verification ≡ true)
                × attest_spec.Accepted policy algorithms challenge.now client_data.now attestation_object.now found
    }
{
    let policy = PasskeyPolicy::new(rp_id, origin);
    match verify_attested(&policy, Algorithms::all(), challenge, client_data, attestation_object) {
        Ok(found) => Some(found),
        Err(_) => None,
    }
}""",
        ("cbor", "ed25519", "enroll", "json", "jws", "jwt", "p256", "passkey", "sha256"),
        ghosts=("use Rattle.stack_attest.specs as attest_spec", "use Rattle.stack_enroll.types as enroll_types",
                "use Rattle.stack_passkey.specs as passkey_spec", "use Rattle.stack_passkey.types as passkey_types"),
    ),
    "base32": Library(
        "Encode and decode Base32, also as a person types it",
        "use stack_base32::decode_lenient;",
        """/// Read the secret that a person typed into an authenticator app. Spaces, hyphens and small letters are
/// fine. It is true exactly if what remains is the Base32 text of some bytes that fit. An empty text gives
/// no bytes, so check the count too.
#[total]
pub fn typed_secret(typed: &[u8], secret: &mut [u8]) -> (usize, bool)
    ensures exact {
        (result.1 ≡ true)
            ↔ ((bytes : List ℕ) × base32_spec.Bytes bytes × (length bytes ≤ length secret.old)
                × (base32_spec.normalise typed.now ≡ base32_spec.encode base32_spec.base32 bytes))
    }
    ensures value {
        result.1 ≡ true
            → take result.0 secret.new ≡ base32_spec.decode base32_spec.base32 (base32_spec.normalise typed.now)
    }
    ensures kept { result.1 ≡ false → result.0 ≡ 0 × secret.new ≡ secret.old }
{
    decode_lenient(typed, secret)
}""",
        ghosts=("from native.List use take", "use Rattle.stack_base32.specs as base32_spec"),
    ),
    "base64": Library(
        "Encode and decode Base64 with a proved round trip",
        "use stack_base64::encode_sextet;",
        """/// The first Base64 character of a message comes from the top six bits of its first byte.
#[total]
pub fn first_character(byte: u8) -> u8
    ensures letter { byte < 104 → result ≡ byte / 4 + 65 }
{
    encode_sextet(byte / 4)
}""",
    ),
    "binary": Library(
        "Read checked 16-bit and 32-bit words in both byte orders",
        "use stack_binary::read_u16_be;",
        """/// Read a big-endian length at the front of a packet.
#[total]
pub fn packet_length(data: &[u8]) -> (usize, u16, bool)
    ensures short { length data.now < 2 → result.0 ≡ 0 × result.2 ≡ false }
    ensures empty { length data.now < 2 → result.1 ≡ 0 }
    ensures full { 2 ≤ length data.now → result.0 ≡ 2 × result.2 ≡ true }
    ensures word {
        2 ≤ length data.now →
            result.1 ≡ get_or data.now 0 0 * 256 + get_or data.now 1 0
    }
{
    read_u16_be(data, 0)
}""",
        ("bytes",),
    ),
    "bits": Library(
        "Align addresses and read or write packed bit fields",
        "use stack_bits::align_down;",
        """/// Round an address down to a block boundary. A block size that is no power of two gives false.
#[total]
pub fn block_start(address: u32, block: u32) -> (u32, bool)
    ensures multiple { result.1 ≡ true → result.0 % block ≡ 0 }
    ensures near { result.1 ≡ true → result.0 ≤ address × address < result.0 + block }
    ensures kept { result.1 ≡ false → result.0 ≡ address }
{
    align_down(address, block)
}""",
    ),
    "blake2b": Library(
        "Hash with BLAKE2b, with or without a key",
        "use stack_blake2b::blake2b512;",
        """/// The BLAKE2b-512 digest of a release file.
#[total]
pub fn release_digest(file: &[u8]) -> [u8; 64]
    ensures value { result ≡ blake2b_spec.blake2b 64 [] file.now }
{
    blake2b512(file)
}""",
        ghosts=("use Rattle.stack_blake2b.specs as blake2b_spec",),
    ),
    "blake2s": Library(
        "Hash with BLAKE2s, with or without a key",
        "use stack_blake2s::blake2s256;",
        """/// A short name for a block of content.
#[total]
pub fn content_id(content: &[u8]) -> [u8; 32]
    ensures value { result ≡ blake2s_spec.blake2s 32 [] content.now }
{
    blake2s256(content)
}""",
        ghosts=("use Rattle.stack_blake2s.specs as blake2s_spec",),
    ),
    "botauth": Library(
        "Check which bot or agent sent a request, by Web Bot Auth",
        "use stack_botauth::{Directory, Forms, check as check_bot, claim as bot_claim};",
        """/// Which bot sent this request to `shop.example`: the host `search.example` or `prices.example`, or None. The bot has to
/// have signed the method, the path and the query too, at most 60 seconds ago. Clocks may differ by 5 seconds.
///
/// `search_keys` is what you fetched from `https://search.example/.well-known/http-message-signatures-directory`, and
/// `prices_keys` the same from the other host. No proof can see where they came from. Give the query with its question
/// mark, and `?` if there is none. The body is not covered, and the same request passes again until it is too old.
#[total]
pub fn known_bot(
    search_keys: &[u8], prices_keys: &[u8], label: &[u8], signature_agent: &[u8], signature_input: &[u8],
    signature: &[u8], method: &[u8], path: &[u8], query: &[u8], now: u64,
) -> Option<&'static [u8]>
    ensures sent {
        (bot : _) → result ≡ Some bot
            → (keys keyid key : List ℕ) × (signed : httpsig_types.Parameters) × (agent : httpsig_types.Component)
                × (((bot.now ≡ bytes "search.example") × (keys ≡ search_keys.now))
                    ⊎ ((bot.now ≡ bytes "prices.example") × (keys ≡ prices_keys.now)))
                × botauth_spec.Accepted bot.now botauth_spec.well_known keys
                    (record { single = true; origin = true; direct = true }) label.now signature_agent.now
                    signature_input.now signature.now
                    (record { identifier = record { now = bytes "\\"@method\\"" }; value = method; required = true }
                        ∷ record { identifier = record { now = bytes "\\"@authority\\"" };
                            value = record { now = bytes "shop.example" }; required = true }
                        ∷ record { identifier = record { now = bytes "\\"@path\\"" }; value = path; required = true }
                        ∷ record { identifier = record { now = bytes "\\"@query\\"" }; value = query; required = true }
                        ∷ agent ∷ [])
                    now 60 5 keyid key signed
    }
    ensures covered {
        result ≢ None
            → let names = botauth_spec.covered label.now signature_input.now in
                (httpsig_spec.among (bytes "\\"@method\\"") names ≡ true)
                    × (httpsig_spec.among (bytes "\\"@authority\\"") names ≡ true)
                    × (httpsig_spec.among (bytes "\\"@path\\"") names ≡ true)
                    × (httpsig_spec.among (bytes "\\"@query\\"") names ≡ true)
    }
{
    let forms = Forms { single: true, origin: true, direct: true };
    let Ok(said) = bot_claim(&forms, label, signature_agent, signature_input) else { return None; };
    let (bot, keys): (&'static [u8], &[u8]) = if said.host == b"search.example" {
        (b"search.example", search_keys)
    } else if said.host == b"prices.example" {
        (b"prices.example", prices_keys)
    } else {
        return None;
    };
    let directory = Directory { host: bot, path: b"/.well-known/http-message-signatures-directory", keys };
    let parts = [
        Component { identifier: b"\\"@method\\"", value: method, required: true },
        // The name of this server, and never the Host header of the request.
        Component { identifier: b"\\"@authority\\"", value: b"shop.example", required: true },
        Component { identifier: b"\\"@path\\"", value: path, required: true },
        Component { identifier: b"\\"@query\\"", value: query, required: true },
        said.agent,
    ];
    let mut work = [0u8; 2048];
    let mut covered = [false; 5];
    let Ok(visitor) = check_bot(
        &directory, &forms, label, signature_agent, signature_input, signature, &parts, now, 60, 5, &mut work, &mut covered,
    ) else { return None; };
    // The prover has to be told whose keys these are, and what was checked.
    prove! {
        ((bot.now ≡ bytes "search.example") × (keys.now ≡ search_keys.now))
            ⊎ ((bot.now ≡ bytes "prices.example") × (keys.now ≡ prices_keys.now))
    };
    prove! {
        (keyid key : List ℕ)
            × botauth_spec.Accepted bot.now botauth_spec.well_known keys.now
                    (record { single = true; origin = true; direct = true }) label.now signature_agent.now
                    signature_input.now signature.now parts now 60 5 keyid key visitor.parameters
    };
    Some(bot)
}""",
        ("ed25519", "httpsig", "json", "jwk", "jws", "jwt", "sha256"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_botauth.specs as botauth_spec",
                "use Rattle.stack_httpsig.specs as httpsig_spec", "use Rattle.stack_httpsig.types as httpsig_types"),
    ),
    "bytes": Library(
        "Encode and decode unsigned words in wire order",
        "use stack_bytes::read_be;",
        """/// Combine a pair of wire bytes into a port number.
#[total]
pub fn port(high: u8, low: u8) -> u16
    ensures wire { result ≡ high * 256 + low }
{
    read_be(high, low)
}""",
    ),
    "calendar": Library(
        "Check leap years, month lengths and dates, and count days",
        "use stack_calendar::is_leap_year;",
        """/// The length of February, 28 or 29 days.
#[total]
pub fn february_days(year: u32) -> u8
    ensures leap { year % 400 ≡ 0 → result ≡ 29 }
    ensures ordinary { year % 4 ≢ 0 → result ≡ 28 }
    ensures range { 28 ≤ result × result ≤ 29 }
{
    if is_leap_year(year) { 29 } else { 28 }
}""",
    ),
    "cbor": Library(
        "Read and write deterministic CBOR",
        "use stack_cbor::parse as parse_cbor;",
        """/// The device and its battery level, from a report that is the CBOR map {"id": a number, "level": 0 to 100}.
///
/// None for anything else: another name, a name too many or too few, a level above 100, a byte after the map, or a
/// longer way to write the same. So a device and a level have exactly one report that is accepted.
#[total]
pub fn battery_report(report: &[u8]) -> Option<(u64, u64)>
    ensures found {
        (id level : ℕ) → result ≡ Some (id, level)
            → (level ≤ 100)
                × cbor_spec.IsMap
                    ((cbor_spec.text_item (bytes "id"), cbor_spec.head 0 id)
                        ∷ (cbor_spec.text_item (bytes "level"), cbor_spec.head 0 level) ∷ [])
                    report.now
    }
    ensures refused {
        result ≡ None → (pairs : List (List ℕ × List ℕ))
            → cbor_spec.IsMap pairs report.now → (id level : ℕ) → id < 2 ^ 64 → level ≤ 100
            → pairs
                ≢ (cbor_spec.text_item (bytes "id"), cbor_spec.head 0 id)
                    ∷ (cbor_spec.text_item (bytes "level"), cbor_spec.head 0 level) ∷ []
    }
{
    let Some(map) = parse_cbor(report) else { return None; };
    let Some(mut pairs) = map.members() else { return None; };
    // The head of a map of two pairs.
    let [0xa2, ..] = report else { return None; };
    let Some((first, id)) = pairs.next() else { return None; };
    let Some((second, level)) = pairs.next() else { return None; };
    // A text has its length in its first byte.
    let [0x62, b'i', b'd'] = first.encoded() else { return None; };
    let [0x65, b'l', b'e', b'v', b'e', b'l'] = second.encoded() else { return None; };
    let Some(id) = id.as_u64() else { return None; };
    let Some(level) = level.as_u64() else { return None; };
    // From here on the map is known: these two pairs, in this order.
    prove! { (pairs : List (List ℕ × List ℕ)) → cbor_spec.IsMap pairs report.now → length pairs ≡ 2 };
    prove! {
        (pairs : List (List ℕ × List ℕ)) → cbor_spec.IsMap pairs report.now
            → pairs
                ≡ (cbor_spec.text_item (bytes "id"), cbor_spec.head 0 id)
                    ∷ (cbor_spec.text_item (bytes "level"), cbor_spec.head 0 level) ∷ []
    };
    if level > 100 {
        // A level above 100 is written in another way than every level that is allowed.
        prove! { (n : ℕ) → n ≤ 100 → cbor_spec.head 0 n ≢ cbor_spec.head 0 level };
        return None;
    }
    Some((id, level))
}""",
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_cbor.specs as cbor_spec"),
    ),
    "chacha20": Library(
        "Encrypt with the ChaCha20 stream cipher, without authentication",
        "use stack_chacha20::xor_stream;",
        """/// Encrypt or decrypt in place. Never use a nonce twice with one key, and add a MAC before use.
#[total]
pub fn crypt(key: &[u8; 32], nonce: &[u8; 12], data: &mut [u8]) -> bool
    ensures value { result ≡ true → data.new ≡ chacha20_spec.chacha20 key.now 1 nonce.now data.old }
    ensures kept { result ≡ false → data.new ≡ data.old }
{
    xor_stream(key, 1, nonce, data)
}""",
        ghosts=("use Rattle.stack_chacha20.specs as chacha20_spec",),
    ),
    "checkpoint": Library(
        "Check that an entry is in a log with a signed checkpoint",
        "use stack_checkpoint::{Key as LogKey, parse_key as parse_log_key, verify_entry};",
        """/// Is this entry number `index` of the log that this key signs for? If the answer is ever wrong, the
/// contract gives two different strings with the same SHA-256.
#[total]
pub fn entry_published(
    key_text: &[u8], origin: &[u8], note: &[u8], entry: &[u8], index: u64, path: &[u8],
) -> bool
    ensures sound {
        result ≡ true
            → (key : checkpoint_types.Key) × (head : checkpoint_types.Checkpoint)
                × checkpoint_spec.IsKey key_text.now key
                × checkpoint_spec.SignedCheckpoint key origin.now note.now head
                × checkpoint_spec.EntryOf head index entry.now
    }
{
    let Some(key) = parse_log_key(key_text) else { return false; };
    entry_signed_by(&key, key_text, origin, note, entry, index, path)
}

/// The same with the key that was read from `key_text`. The `requires` tells the prover which key it is.
#[total]
fn entry_signed_by(
    log_key: &LogKey<'_>, key_text: &[u8], origin: &[u8], note: &[u8], entry: &[u8], index: u64, path: &[u8],
) -> bool
    requires { checkpoint_spec.IsKey key_text.now log_key.now }
    ensures sound {
        result ≡ true
            → (key : checkpoint_types.Key) × (head : checkpoint_types.Checkpoint)
                × checkpoint_spec.IsKey key_text.now key
                × checkpoint_spec.SignedCheckpoint key origin.now note.now head
                × checkpoint_spec.EntryOf head index entry.now
    }
{
    verify_entry(log_key, origin, note, entry, index, path)
}""",
        ("base64", "ed25519", "hex", "merkle", "sha256"),
        ghosts=("use Rattle.stack_checkpoint.specs as checkpoint_spec",
                "use Rattle.stack_checkpoint.types as checkpoint_types"),
    ),
    "checksum": Library(
        "Compute Adler-32, Fletcher-16 and the Internet checksum",
        "use stack_checksum::adler32;",
        """/// Compare a zlib trailer with the checksum of the data before it.
#[total]
pub fn trailer_matches(data: &[u8], trailer: u32) -> bool
    ensures exact { result ≡ true ↔ trailer ≡ checksum_spec.adler32 data.now }
{
    adler32(data) == trailer
}""",
        ghosts=("use Rattle.stack_checksum.specs as checksum_spec",),
    ),
    "codeflow": Library(
        "Check redirect URIs and PKCE in an OAuth authorization server",
        "use stack_codeflow::{Kind as RedirectKind, Pkce, Policy as PkcePolicy, check_request as check_challenge};\n"
        "use stack_codeflow::{check_token as check_verifier, redirect_allowed, redirect_kind};",
        """/// Whether a client may register this redirect URI. `native`: you know that the client is an app on a phone or a computer.
/// That a client says so itself proves nothing.
#[total]
pub fn may_register(native: bool, uri: &[u8]) -> bool
    ensures checked {
        result ≡ true
            → codeflow_spec.IsRedirect codeflow_types.Https uri.now
                ⊎ ((native ≡ true) × ((kind : codeflow_types.Kind) × codeflow_spec.IsRedirect kind uri.now))
    }
{
    match redirect_kind(uri) {
        Some(RedirectKind::Https) => true,
        Some(RedirectKind::Loopback) | Some(RedirectKind::Private) => native,
        None => false,
    }
}

/// What to do with an authorization request that is refused.
#[derive(Copy, Clone, PartialEq, Eq)]
#[total]
pub enum Refused {
    /// Show an error to the person. Never redirect to this URI.
    ShowError,
    /// The redirect URI is right, and PKCE is not. Send `invalid_request` to the client at this URI.
    TellClient,
}

/// Check an authorization request. `registered` is what this client has registered. Decode the parameters once before the
/// call, and refuse a request that has one of them twice.
///
/// After Ok, let the person sign in and agree. Then store four things with the new code: the challenge that comes back, the
/// client, the redirect URI as it was sent, and the time.
#[total]
pub fn authorize<'a>(
    registered: &[&[u8]], redirect: &[u8], challenge: Option<&'a [u8]>, method: Option<&[u8]>,
) -> Result<&'a [u8], Refused>
    ensures checked {
        (stored : _) → result ≡ Ok stored
            → codeflow_spec.Allowed registered.now redirect.now × codeflow_spec.IsChallenge stored.now
                × (challenge ≡ Some stored)
                × ((name : RefValue (List ℕ)) × (method ≡ Some name) × (name.now ≡ [ 83, 50, 53, 54 ])) -- S256
    }
    ensures told { result ≡ Err types.TellClient → codeflow_spec.Allowed registered.now redirect.now }
{
    if !redirect_allowed(registered, redirect) {
        return Err(Refused::ShowError);
    }
    match check_challenge(PkcePolicy::Required, challenge, method) {
        Ok(Some(stored)) => Ok(stored),
        Ok(None) => Err(Refused::TellClient),
        Err(_) => Err(Refused::TellClient),
    }
}

/// Check a token request. `stored` and `redirect_before` are what you stored with the code. `may_leave_out` is true only for a
/// client that follows OAuth 2.1, which has no `redirect_uri` in this request.
///
/// Do this yourself before the call: look the code up, and refuse it if you do not know it, if it is older than a few minutes
/// or if it belongs to another client. If a client has a secret or a key, check that too. A code counts only once. Mark it as used in
/// one step with the lookup, so that two requests at the same time cannot both have it. If it comes again, refuse the
/// request and revoke the tokens that came from it.
#[total]
pub fn redeem(
    stored: Option<&[u8]>, verifier: Option<&[u8]>, redirect_before: &[u8], redirect_now: Option<&[u8]>,
    may_leave_out: bool,
) -> bool
    ensures checked {
        result ≡ true
            → ((challenge text : RefValue (List ℕ)) × (stored ≡ Some challenge) × (verifier ≡ Some text)
                × (challenge.now ≡ codeflow_spec.challenge_of text.now))
    }
    ensures same { (uri : _) → result ≡ true → redirect_now ≡ Some uri → redirect_before.now ≡ uri.now }
    ensures left_out { result ≡ true → redirect_now ≡ None → may_leave_out ≡ true }
{
    // The same bytes, also in the port. `redirect_allowed` would let another port through.
    let same = match redirect_now {
        Some(uri) => redirect_before == uri,
        None => may_leave_out,
    };
    match check_verifier(PkcePolicy::Required, stored, verifier) {
        Ok(Pkce::Verified) => same,
        Ok(Pkce::NotUsed) => false,
        Err(_) => false,
    }
}""",
        ("ipaddr", "jws", "sha256", "tagcmp", "weburl"),
        ghosts=("from RattleOwnership.References use RefValue", "use Rattle.stack_codeflow.specs as codeflow_spec",
                "use Rattle.stack_codeflow.types as codeflow_types"),
        rules=("from Rattle.core.specs.Lemmas.Auto use with_elements",),
    ),
    "cose": Library(
        "Check and make signed CBOR messages in the form COSE_Sign1",
        "use stack_cose::{Context as CoseContext, Form as CoseForm, verify_ed25519 as verify_cose};",
        """/// The order in a signed COSE message of at most 1000 bytes, or None. The key has to be that of the customer, and the
/// message has to be signed as an order of this shop: a right signature for another purpose is refused.
///
/// The same order passes again. Put a number into it, and remember the numbers that you have seen.
#[total]
pub fn signed_order<'a>(customer_key: &[u8; 32], message: &'a [u8]) -> Option<&'a [u8]>
    ensures signed {
        (order : _) → result ≡ Some order
            → (header : List ℕ)
                × cose_spec.Signed (cose_spec.Ed25519Right customer_key.now) cose_spec.ed25519_numbers cose_types.Tagged
                    none (bytes "shop.example/v1/order") [] message.now header order.now
    }
    ensures refused {
        result ≡ None → length message.now ≤ 1000 → (header order : List ℕ)
            → cose_spec.Signed (cose_spec.Ed25519Right customer_key.now) cose_spec.ed25519_numbers cose_types.Tagged
                none (bytes "shop.example/v1/order") [] message.now header order
            → ⊥
    }
{
    if message.len() > 1000 {
        return None;
    }
    // Another text for each kind of message, so that none can be taken for another.
    let context = CoseContext { form: CoseForm::Tagged, external: b"shop.example/v1/order", understood: &[] };
    let mut work = [0u8; 1100];
    let Ok(it) = verify_cose(customer_key, message, None, context, &mut work) else { return None; };
    // The prover has to be told which header was signed.
    prove! {
        cose_spec.Signed (cose_spec.Ed25519Right customer_key.now) cose_spec.ed25519_numbers cose_types.Tagged none
            (bytes "shop.example/v1/order") [] message.now it.protected.text.now it.payload.now
    };
    Some(it.payload)
}""",
        ("cbor", "ed25519", "p256", "p256ct", "p256sign", "sha256"),
        ghosts=("from std.Option use none", "from text.TextBytes use bytes", "use Rattle.stack_cose.specs as cose_spec",
                "use Rattle.stack_cose.types as cose_types"),
    ),
    "crc": Library(
        "Compute CRC-32 and CRC-16/CCITT-FALSE, whole or in pieces",
        "use stack_crc::crc32;",
        """/// Compare the CRC-32 stored beside a record with the record itself.
#[total]
pub fn record_intact(record: &[u8], stored: u32) -> bool
    ensures exact { result ≡ true ↔ stored ≡ crc_spec.crc32 record.now }
{
    crc32(record) == stored
}""",
        ghosts=("use Rattle.stack_crc.specs as crc_spec",),
    ),
    "cwt": Library(
        "Check and make CBOR Web Tokens with Ed25519 or ES256",
        "use stack_cwt::{Claims as CwtClaims, NewClaims, Policy as CwtPolicy};\n"
        "use stack_cwt::{sign_ed25519 as sign_cwt, verify_ed25519 as verify_cwt};",
        """/// The issuer makes a token that lets `user` use the service `audience` for ten minutes. The token is the first bytes of
/// `out`, as many as the result says. `now` is the time in seconds since 1970. `seed` is the secret key. Sign nothing
/// else with it.
///
/// `check_token` lets the token in until it ends, with the public key of `seed` and the same two names. `accepted` says so:
/// `Suits` compares the time and the names with the policy. None means that there is no token, for example because a name
/// is too long or `out` too short. Then `out` is as it was.
#[total]
pub fn issue_token(
    seed: &[u8; 32], issuer: &str, audience: &str, user: &str, now: u64, out: &mut [u8],
) -> Option<usize>
    ensures fits { (size : ℕ) → result ≡ Some size → size ≤ length out.new }
    ensures accepted {
        (size : ℕ) → result ≡ Some size → (claims : cwt_types.NewClaims)
            → claims.issuer ≡ Some issuer → claims.subject ≡ Some user → claims.audience ≡ Some audience
            → claims.expires ≡ Some (now + 600) → claims.not_before ≡ None → claims.issued_at ≡ None → claims.id ≡ None
            → (policy : cwt_types.Policy) (time : ℕ) → cwt_spec.Suits policy time claims
            → cwt_spec.AcceptedEd25519 (ed25519_spec.public_key seed.now) policy time (take size out.new)
                cwt_spec.eddsa_header (cwt_spec.payload_of claims) (cwt_spec.saying claims)
    }
    ensures kept { result ≡ None → out.new ≡ out.old }
{
    let Some(end) = now.checked_add(600) else { return None; };
    let mut claims = NewClaims::until(end);
    claims.issuer = Some(issuer);
    claims.audience = Some(audience);
    claims.subject = Some(user);
    let mut work = [0u8; 512];
    match sign_cwt(seed, &claims, &mut work, out) {
        Ok(size) => Some(size),
        Err(_) => None,
    }
}

/// The service checks a token of at most 1000 bytes. `key` is the public key of this issuer, from a source that you trust
/// and never from the token. `audience` is the name of the service itself. The user is in `subject`.
///
/// Everybody who sees a token can use it until it ends, so send it only over TLS. With a clock that stands at 0 nothing
/// ends, so refuse every token until the clock is set.
#[total]
pub fn check_token<'a>(
    key: &[u8; 32], issuer: &[u8], audience: &[u8], token: &'a [u8], now: u64,
) -> Option<CwtClaims<'a>>
    ensures live {
        (claims : cwt_types.Claims) → result ≡ Some claims
            → (end : ℕ) × (claims.expires ≡ Some end) × (now < end)
    }
    ensures accepted {
        (claims : cwt_types.Claims) → result ≡ Some claims
            → (policy : cwt_types.Policy) × (policy.issuer ≡ Some issuer) × (policy.audience ≡ Some audience)
                × cwt_spec.AcceptedEd25519 key.now policy now token.now claims.protected.text.now claims.set.text.now
                    (cwt_spec.said claims)
    }
    ensures refused {
        result ≡ None → length token.now ≤ 1000 → (policy : cwt_types.Policy)
            → policy.issuer ≡ Some issuer → policy.audience ≡ Some audience
            → policy.expiry_required ≡ true → policy.leeway ≡ 0
            → (header payload : List ℕ) (said : cwt_spec.Said)
            → cwt_spec.AcceptedEd25519 key.now policy now token.now header payload said → ⊥
    }
{
    if token.len() > 1000 {
        return None;
    }
    let policy = CwtPolicy::new(Some(issuer), Some(audience));
    let mut work = [0u8; 1100];
    // The prover has to be told that there is only one such policy.
    prove! {
        (other : cwt_types.Policy) → other.issuer ≡ Some issuer → other.audience ≡ Some audience
            → other.expiry_required ≡ true → other.leeway ≡ 0 → other ≡ policy
    };
    match verify_cwt(key, token, &policy, now, &mut work) {
        Ok(claims) => {
            prove! { cwt_spec.HasExpiry policy claims.expires };
            prove! { cwt_spec.Unexpired policy now claims.expires };
            Some(claims)
        }
        Err(_) => None,
    }
}""",
        ("cbor", "cose", "ed25519", "p256sign"),
        ghosts=("from native.List use take", "use Rattle.stack_cwt.specs as cwt_spec",
                "use Rattle.stack_cwt.types as cwt_types", "use Rattle.stack_ed25519.specs as ed25519_spec"),
    ),
    "digest": Library(
        "Check and write the HTTP fields Content-Digest and Repr-Digest",
        "use stack_digest::check as check_digest;",
        """/// The SHA-256 of an upload, as a name to store it under, or None if the upload is not what its header
/// `Content-Digest` says. Every `sha-256` and `sha-512` in the header has to fit. One with only a `sha-512` is refused.
///
/// This finds an upload that was damaged or cut short. It does not say who sent it: whoever changes the body can change
/// the header too. Limit the length of the body before you call this.
#[total]
pub fn upload_name(content_digest: &[u8], body: &[u8]) -> Option<[u8; 32]>
    ensures fits {
        (name : List ℕ) → result ≡ Some name
            → digest_spec.Fits content_digest.now body.now × (digest_spec.given256 content_digest.now ≡ [ name ])
    }
    ensures refused {
        result ≡ None → digest_spec.Fits content_digest.now body.now → digest_spec.given256 content_digest.now ≡ []
    }
{
    match check_digest(content_digest, body) {
        Ok(digests) => digests.sha256,
        Err(_) => None,
    }
}""",
        ("base64", "sha256", "sha512"),
        ghosts=("use Rattle.stack_digest.specs as digest_spec",),
    ),
    "dpop": Library(
        "Check DPoP proofs, so that a stolen access token is not enough",
        "use stack_dpop::{Allowed as ProofAlgorithms, Binding as TokenBinding, Bound as BoundToken, Expected as ExpectedProof};\n"
        "use stack_dpop::{Nonces as ProofNonces, Proof as DpopProof, Purpose as ProofPurpose, Refusal as ProofRefusal};\n"
        "use stack_dpop::{Replay as ProofReplay, binding as token_binding, check as check_proof};",
        r"""/// Why a request is answered with the status 401. `dpop_challenge` gives the header for it.
#[derive(Copy, Clone, PartialEq)]
#[total]
pub enum Denied {
    /// The access token is tied to no key, or its `cnf` cannot be read.
    NotBound,
    /// The proof is refused. Count the reasons in your logs, without proofs and tokens.
    BadProof(ProofRefusal),
    /// The proof was used before.
    Replayed,
}

/// Check a request to your API that has `Authorization: DPoP`. The library is not audited, no independent review.
///
/// - `origin` comes from your configuration, such as `https://api.example`, without a slash at the end. Never take it from
///   Host or X-Forwarded-Host: then a proof for another server would pass here.
/// - `target` is the path as the client sent it, with its escapes. A query may follow. Refuse a target with a `#`.
/// - `token` is the text behind `DPoP`. Check the token itself first: signature, dates, issuer and audience. `claims` is its
///   JSON. If you ask by introspection, look first whether `active` is true.
/// - `proofs` has the values of all `DPoP` headers, one item for each. `now` is the time in seconds since 1970.
///
/// Refuse a request with two Authorization headers, and a token that comes as Bearer. A proof says nothing about the body.
/// After Ok, do nothing for the request yet. Put `replay()` of the proof in the store, and go on with `dpop_first_use`.
#[total]
pub fn dpop_request(
    origin: &[u8], method: &[u8], target: &[u8], token: &[u8], claims: &[u8], proofs: &[&[u8]], now: u64,
) -> Result<DpopProof, Denied>
    ensures exact {
        (tied : dpop_types.Binding) → dpop_spec.IsBinding tied claims.now →
            ((jkt : List ℕ) → tied ≡ dpop_types.ToKey jkt →
                let wanted : dpop_types.Expected = record {
                    method = method; origin = origin; target = target; time = now; past = 300; future = 60;
                    allowed = dpop_types.Either; nonce = dpop_types.NotAsked;
                    purpose = dpop_types.AccessToken (record { token = token; jkt = record { now = jkt } })
                } in
                    ((proof : dpop_types.Proof) → result ≡ Ok proof ↔ dpop_spec.Accepted wanted proofs.now proof)
                        × ((why : dpop_types.Refusal) → result ≡ Err (types.BadProof why) → dpop_spec.Because why wanted proofs.now)
                        × (result ≢ Err types.NotBound) × (result ≢ Err types.Replayed))
            × ((tied ≡ dpop_types.NotBound) ⊎ (tied ≡ dpop_types.Otherwise) → result ≡ Err types.NotBound)
    }
{
    let jkt = match token_binding(claims) {
        TokenBinding::ToKey(jkt) => jkt,
        TokenBinding::NotBound => return Err(Denied::NotBound),
        TokenBinding::Otherwise => return Err(Denied::NotBound),
    };
    let purpose = ProofPurpose::AccessToken(BoundToken { token, jkt: &jkt });
    let expected = ExpectedProof {
        method, origin, target, time: now, past: 300, future: 60, allowed: ProofAlgorithms::Either,
        nonce: ProofNonces::NotAsked, purpose,
    };
    match check_proof(proofs, expected) {
        Ok(proof) => Ok(proof),
        Err(why) => Err(Denied::BadProof(why)),
    }
}

/// The last step. Serve the request only after Ok, which has the thumbprint of the client's key.
///
/// The store is yours. All your servers share it. Look and insert in one atomic step: `new` is true only if `replay()` was not
/// there and now it is. If the store does not answer, or is full, refuse the request. Keep an entry through the whole second
/// `until()`, in which the proof still passes: a lifetime of `until() - now` seconds is too short. Take one more, and as many
/// as your clocks can differ.
#[total]
pub fn dpop_first_use(proof: DpopProof, new: bool) -> Result<[u8; 43], Denied>
    ensures first { new ≡ true → result ≡ Ok proof.jkt }
    ensures again { new ≡ false → result ≡ Err types.Replayed }
{
    match proof.finish(if new { ProofReplay::First } else { ProofReplay::Seen }) {
        Some(jkt) => Ok(jkt),
        None => Err(Denied::Replayed),
    }
}

/// The value of `WWW-Authenticate` for the answer 401.
#[total]
pub fn dpop_challenge(why: Denied) -> &'static [u8]
    ensures token {
        (why ≡ types.NotBound) ⊎ (why ≡ types.BadProof dpop_types.OtherKey)
            → result.now ≡ bytes "DPoP error=\"invalid_token\", algs=\"ES256 EdDSA\""
    }
    ensures proof {
        why ≢ types.NotBound → why ≢ types.BadProof dpop_types.OtherKey
            → result.now ≡ bytes "DPoP error=\"invalid_dpop_proof\", algs=\"ES256 EdDSA\""
    }
{
    match why {
        Denied::NotBound => b"DPoP error=\"invalid_token\", algs=\"ES256 EdDSA\"",
        Denied::BadProof(ProofRefusal::OtherKey) => b"DPoP error=\"invalid_token\", algs=\"ES256 EdDSA\"",
        _ => b"DPoP error=\"invalid_dpop_proof\", algs=\"ES256 EdDSA\"",
    }
}""",
        ("ed25519", "ipaddr", "json", "jwk", "jws", "jwt", "sha256", "weburl"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_dpop.specs as dpop_spec",
                "use Rattle.stack_dpop.types as dpop_types"),
        rules=("from Rattle.core.specs.Lemmas.Auto use with_elements",),
    ),
    "ed25519": Library(
        "Sign messages and check signatures with Ed25519",
        "use stack_ed25519::sign;",
        """/// Sign a note with 32 secret random bytes. Anyone with the public key can check it.
#[total]
pub fn sign_note(seed: &[u8; 32], note: &[u8]) -> [u8; 64]
    ensures value { result ≡ ed25519_spec.sign seed.now note.now }
{
    sign(seed, note)
}""",
        ("sha512",),
        ghosts=("use Rattle.stack_ed25519.specs as ed25519_spec",),
    ),
    "enroll": Library(
        "Check the registration of a passkey on the server",
        "use stack_enroll::{Algorithms, Registration, verify as verify_registration};",
        """/// Check the registration of a passkey, and hand back what a server stores: the credential id, the public key, the
/// sign count and the flags. `challenge` is the random bytes that you sent for this registration. Accept them once.
/// Then see that no user has this credential id yet, and store it for the user who started the registration. Both
/// are left to you.
///
/// Only the attestation format `none` is accepted. It proves nothing about the device, and no signature is
/// checked. The first login shows that the user has the private key.
///
/// Ed25519 keys of small order are refused, because anyone can sign for them. Core accepted them up to version 0.26.0. If
/// you have stored Ed25519 keys from then, ask `has_small_order` of `stack_ed25519` about each one, and remove those for which
/// it is true.
#[total]
pub fn passkey_registration<'a>(
    rp_id: &[u8], origin: &[u8], challenge: &[u8], client_data: &[u8], attestation_object: &'a [u8],
) -> Option<Registration<'a>>
    ensures verified { (found : enroll_types.Registration) → result ≡ Some found → found.user_verified ≡ true }
    ensures strong { (found : enroll_types.Registration) → result ≡ Some found → enroll_spec.Strong found.key }
    ensures accepted {
        (found : enroll_types.Registration) → result ≡ Some found
            → (policy : passkey_types.Policy) × (algorithms : enroll_types.Algorithms)
                × (policy.rp_id ≡ rp_id) × (policy.origin ≡ origin)
                × enroll_spec.Accepted policy algorithms challenge.now client_data.now attestation_object.now found
    }
{
    let policy = PasskeyPolicy::new(rp_id, origin);
    match verify_registration(&policy, Algorithms::all(), challenge, client_data, attestation_object) {
        Ok(found) => Some(found),
        Err(_) => None,
    }
}""",
        ("ed25519", "json", "jws", "jwt", "p256", "passkey", "sha256"),
        ghosts=("use Rattle.stack_enroll.specs as enroll_spec", "use Rattle.stack_enroll.types as enroll_types",
                "use Rattle.stack_passkey.types as passkey_types"),
    ),
    "frames": Library(
        "Read length-prefixed messages and report split or oversized frames",
        "use stack_frames::read_frame;",
        """/// Accept at most 1024 payload bytes. Status 0 is complete, 1 needs more, 2 is oversized.
#[total]
pub fn next_message(data: &[u8], cursor: usize, eof: bool) -> (usize, u16, u8)
    ensures size {
        cursor + 2 ≤ length data.now →
            result.1 ≡ get_or data.now cursor 0 * 256 + get_or data.now (cursor + 1) 0
    }
    ensures complete { result.1 ≤ 1024 → cursor + 2 + result.1 ≤ length data.now → result.2 ≡ 0 }
    ensures consumed { result.2 ≡ 0 → result.0 ≡ cursor + 2 + result.1 × result.0 ≤ length data.now }
    ensures oversized { 1024 < result.1 → result.2 ≡ 2 }
    ensures retry { result.2 ≢ 0 → result.0 ≡ cursor }
{
    read_frame(data, cursor, 1024, eof)
}""",
        ("binary",),
    ),
    "hex": Library(
        "Encode and decode hexadecimal with a proved round trip",
        "use stack_hex::encode_nibble;",
        """/// The two lowercase hex digits of a byte, high digit first.
#[total]
pub fn hex_pair(byte: u8) -> (u8, u8)
    ensures high { result.0 ≡ hex_spec.digit (byte / 16) }
    ensures low { result.1 ≡ hex_spec.digit (byte % 16) }
{
    (encode_nibble(byte / 16), encode_nibble(byte % 16))
}""",
        ghosts=("use Rattle.stack_hex.specs as hex_spec",),
    ),
    "hkdf": Library(
        "Derive keys with HKDF-SHA-256",
        "use stack_hkdf::expand;",
        """/// Derive a 32-byte key for one purpose from a pseudorandom key. The label keeps purposes apart.
#[total]
pub fn purpose_key(prk: &[u8; 32], label: &[u8], key: &mut [u8; 32]) -> bool
    ensures value { key.new ≡ hkdf_spec.expand prk.now label.now 32 }
    ensures always { result ≡ true }
{
    expand(prk, label, key)
}""",
        ("hmac", "sha256"),
        ghosts=("use Rattle.stack_hkdf.specs as hkdf_spec",),
    ),
    "hkdf512": Library(
        "Derive keys with HKDF-SHA-512 and HKDF-SHA-384",
        "use stack_hkdf512::{expand_sha512, extract_sha512};",
        """/// The two keys of one end of a connection: the first for what it sends, the second for what it receives. Both
/// ends call this with the same secret and salt, and one of them is the client. What one end sends with is then
/// what the other receives with, and each direction has a label of its own.
///
/// `secret` is the result of a key exchange, and not a password. Put the name of your protocol in the two labels.
#[total]
pub fn connection_keys(secret: &[u8], salt: &[u8], client: bool) -> ([u8; 32], [u8; 32])
    ensures client_end {
        client ≡ true
            → (result.0 ≡ hkdf512_spec.expand_sha512 (hkdf512_spec.extract_sha512 salt.now secret.now)
                    (bytes "example v1 client to server") 32)
                × (result.1 ≡ hkdf512_spec.expand_sha512 (hkdf512_spec.extract_sha512 salt.now secret.now)
                    (bytes "example v1 server to client") 32)
    }
    ensures server_end {
        client ≡ false
            → (result.0 ≡ hkdf512_spec.expand_sha512 (hkdf512_spec.extract_sha512 salt.now secret.now)
                    (bytes "example v1 server to client") 32)
                × (result.1 ≡ hkdf512_spec.expand_sha512 (hkdf512_spec.extract_sha512 salt.now secret.now)
                    (bytes "example v1 client to server") 32)
    }
{
    let prk = extract_sha512(salt, secret);
    let mut to_server = [0u8; 32];
    let mut to_client = [0u8; 32];
    expand_sha512(&prk, b"example v1 client to server", &mut to_server);
    expand_sha512(&prk, b"example v1 server to client", &mut to_client);
    if client { (to_server, to_client) } else { (to_client, to_server) }
}""",
        ("hmac512", "sha512"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_hkdf512.specs as hkdf512_spec"),
    ),
    "hmac": Library(
        "Make and check HMAC-SHA-256 tags",
        "use stack_hmac::verify;",
        """/// Accept a signed request only when its whole HMAC tag is right.
#[total]
pub fn request_signed(key: &[u8; 32], request: &[u8], tag: &[u8]) -> bool
    ensures signed { result ≡ true → tag.now ≡ hmac_spec.hmac key.now request.now }
{
    verify(key, request, tag)
}""",
        ("sha256", "tagcmp"),
        ghosts=("use Rattle.stack_hmac.specs as hmac_spec",),
    ),
    "hmac512": Library(
        "Make and check HMAC-SHA-512 and HMAC-SHA-384 tags",
        "use stack_hmac512::verify_sha512;",
        """/// The message of a packet that ends with its HMAC-SHA-512 tag of 64 bytes, or None if the tag is wrong. A key of
/// fewer than 64 bytes is refused, as RFC 7518 asks for HS512.
///
/// An old packet is as right as a new one. Put a counter or a time in the message to refuse one that comes twice.
#[total]
pub fn tagged_message<'a>(key: &[u8], packet: &'a [u8]) -> Option<&'a [u8]>
    ensures right {
        (message : _) → result ≡ Some message
            → (64 ≤ length key.now) × (64 ≤ length packet.now)
                × (message.now ≡ take (length packet.now - 64) packet.now)
                × (drop (length packet.now - 64) packet.now ≡ hmac512_spec.hmac_sha512 key.now message.now)
    }
    ensures refused {
        result ≡ None → 64 ≤ length key.now → 64 ≤ length packet.now
            → drop (length packet.now - 64) packet.now
                ≢ hmac512_spec.hmac_sha512 key.now (take (length packet.now - 64) packet.now)
    }
{
    if key.len() < 64 {
        return None;
    }
    let Some((message, tag)) = packet.split_last_chunk::<64>() else { return None; };
    if verify_sha512(key, message, tag) { Some(message) } else { None }
}""",
        ("sha512", "tagcmp"),
        ghosts=("use Rattle.stack_hmac512.specs as hmac512_spec",),
    ),
    "hpke": Library(
        "Encrypt to a public key with HPKE",
        "use stack_hpke::open_base;",
        """/// Open a message that was sealed to your public key, in place. A refused message stays as it was.
/// Anyone with the public key can send one, so a right message does not say who sent it.
#[total]
pub fn open_message(
    enc: &[u8; 32], secret: &[u8; 32], info: &[u8], header: &[u8], body: &mut [u8], tag: &[u8; 16],
) -> bool
    ensures opened {
        result ≡ true
            → hpke_spec.ContextOpens (hpke_spec.SetupBaseR enc.now secret.now info.now) header.now
                (body.old ++ tag.now) body.new
    }
    ensures accepts {
        (text : List ℕ) → (hpke_spec.Refused secret.now enc.now → ⊥)
            → hpke_spec.ContextOpens (hpke_spec.SetupBaseR enc.now secret.now info.now) header.now
                (body.old ++ tag.now) text
            → (result ≡ true) × (body.new ≡ text)
    }
    ensures kept { result ≡ false → body.new ≡ body.old }
{
    open_base(enc, secret, info, header, body, tag)
}""",
        ("aead", "chacha20", "hkdf", "hmac", "poly1305", "sha256", "x25519"),
        ghosts=("use Rattle.stack_hpke.specs as hpke_spec",),
    ),
    "hpkep256": Library(
        "Encrypt to a public key with HPKE and P-256",
        "use stack_hpkep256::{Aead as HpkeAead, open_base as open_p256, seal_base as seal_p256};",
        """/// A client seals a report to the public key of a server. This encrypts `data` in place. If the result is Some, send
/// its two values and `data`. If it is None, send nothing: `data` is still your text.
///
/// `ephemeral` has to be 32 fresh random bytes for every call. Never use them before or after: using them twice gives
/// the texts away. They also open this report, so erase them after the call. `server_key` has to be the real key of the
/// server, from a source that you trust.
///
/// Everybody can see how long the text is. Pad it if that matters. Whoever gets the secret of the server later can read
/// all old reports, so change that key from time to time. The library is not audited. Do not protect real secrets with it.
#[total]
pub fn seal_report(
    server_key: &[u8; 65], ephemeral: &[u8; 32], data: &mut [u8],
) -> Option<([u8; 65], [u8; 16])>
    ensures readable {
        (enc tag secret : List ℕ) → result ≡ Some (enc, tag) → hpkep256_spec.pk secret ≡ Ok server_key.now
            → hpkep256_spec.OpenBase hpkep256_types.Aes128Gcm enc secret (bytes "shop.example report v1") []
                (data.new ++ tag) ≡ Ok data.old
    }
    ensures made {
        (enc tag : List ℕ) → result ≡ Some (enc, tag)
            → hpkep256_spec.SealBase hpkep256_types.Aes128Gcm ephemeral.now server_key.now
                (bytes "shop.example report v1") [] data.old ≡ Ok (enc, data.new ++ tag)
    }
    ensures refused {
        result ≡ None → (data.new ≡ data.old)
            × (why : hpkep256_types.Refusal) × (hpkep256_spec.SealBase hpkep256_types.Aes128Gcm ephemeral.now
                server_key.now (bytes "shop.example report v1") [] data.old ≡ Err why)
    }
{
    // Put the name of your own protocol here, in `open_report` and in the contracts.
    match seal_p256(HpkeAead::Aes128Gcm, ephemeral, server_key, b"shop.example report v1", &[], data) {
        Ok(sent) => Some(sent),
        Err(_) => None,
    }
}

/// The server opens a report in place. If the result is false, `data` is as it was. Then give the sender one answer,
/// whatever the reason is.
///
/// Anyone with the public key can send a report, so a right one does not say who sent it. The same report opens again.
/// Put a number into it, and remember the numbers that you have seen. Use `secret` for nothing else.
#[total]
pub fn open_report(secret: &[u8; 32], enc: &[u8; 65], data: &mut [u8], tag: &[u8; 16]) -> bool
    ensures opened {
        result ≡ true
            → hpkep256_spec.OpenBase hpkep256_types.Aes128Gcm enc.now secret.now (bytes "shop.example report v1") []
                (data.old ++ tag.now) ≡ Ok data.new
    }
    ensures accepts {
        (text : List ℕ)
            → hpkep256_spec.OpenBase hpkep256_types.Aes128Gcm enc.now secret.now (bytes "shop.example report v1") []
                (data.old ++ tag.now) ≡ Ok text
            → (result ≡ true) × (data.new ≡ text)
    }
    ensures kept { result ≡ false → data.new ≡ data.old }
{
    open_p256(HpkeAead::Aes128Gcm, enc, secret, b"shop.example report v1", &[], data, tag).is_ok()
}""",
        ("aead", "aesgcm", "chacha20", "hkdf", "hmac", "hpke", "p256", "p256ct", "p256dh", "p256sign", "poly1305",
         "sha256", "shamir"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_hpkep256.specs as hpkep256_spec",
                "use Rattle.stack_hpkep256.types as hpkep256_types"),
        rules=("from Rattle.stack_hpkep256.specs.Lemmas.RoundTrip use base-open-seal",),
    ),
    "httpsig": Library(
        "Check and make HTTP Message Signatures with Ed25519",
        "use stack_httpsig::{Component, Parameters as RequestParameters, verify as verify_request};",
        """/// Let a request in, and hand back what its signature says. The signature with this label has to be right for the
/// key, it has to cover the method, the authority, the path and the query, and it was made at most 60 seconds ago.
/// Clocks may differ by 5 seconds.
///
/// For the authority, pass the name of your own server, and never the Host header. Otherwise another site that got a
/// signed request can send it on to you. Pass the other three as they stand in the request: the query with its
/// question mark, and nothing decoded. The body is not covered, and the same request passes again until it is too old. If
/// that matters to you, also cover `content-digest` and compare it with the body, and remember each `nonce`.
/// None for anything else, and also if the text that was signed is longer than 2048 bytes.
#[total]
pub fn admit_request<'a>(
    key: &[u8; 32], label: &[u8], signature_input: &'a [u8], signature: &[u8], method: &[u8], authority: &[u8],
    path: &[u8], query: &[u8], now: u64,
) -> Option<RequestParameters<'a>>
    ensures signed {
        (said : httpsig_types.Parameters) → result ≡ Some said
            → httpsig_spec.Right key.now label.now signature_input.now signature.now
                (record { identifier = record { now = bytes "\\"@method\\"" }; value = method; required = true }
                    ∷ record { identifier = record { now = bytes "\\"@authority\\"" }; value = authority; required = true }
                    ∷ record { identifier = record { now = bytes "\\"@path\\"" }; value = path; required = true }
                    ∷ record { identifier = record { now = bytes "\\"@query\\"" }; value = query; required = true }
                    ∷ [])
                now 60 5 said
    }
    ensures covered {
        (said : httpsig_types.Parameters) → result ≡ Some said
            → let names = httpsig_spec.covered_by (httpsig_spec.value_at label.now signature_input.now) in
                (httpsig_spec.among (bytes "\\"@method\\"") names ≡ true)
                    × (httpsig_spec.among (bytes "\\"@authority\\"") names ≡ true)
                    × (httpsig_spec.among (bytes "\\"@path\\"") names ≡ true)
                    × (httpsig_spec.among (bytes "\\"@query\\"") names ≡ true)
    }
    ensures fresh {
        (said : httpsig_types.Parameters) → result ≡ Some said
            → (said.created ≤ now + 5) × (now ≤ said.created + 65)
    }
{
    let parts = [
        Component { identifier: b"\\"@method\\"", value: method, required: true },
        Component { identifier: b"\\"@authority\\"", value: authority, required: true },
        Component { identifier: b"\\"@path\\"", value: path, required: true },
        Component { identifier: b"\\"@query\\"", value: query, required: true },
    ];
    let mut work = [0u8; 2048];
    let mut covered = [false; 4];
    match verify_request(key, label, signature_input, signature, &parts, now, 60, 5, &mut work, &mut covered) {
        Ok(said) => Some(said),
        Err(_) => None,
    }
}""",
        ("base64", "ed25519"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_httpsig.specs as httpsig_spec",
                "use Rattle.stack_httpsig.types as httpsig_types"),
    ),
    "inverse": Library(
        "Find a modular inverse, or learn that there is none",
        "use stack_inverse::mod_inverse_u32;",
        """/// The number that undoes multiplication by `a` modulo `m`, or false when there is none.
#[total]
pub fn undo_multiplier(a: u32, m: u32) -> (u32, bool)
    ensures undoes { result.1 ≡ true → a * result.0 % m ≡ 1 }
    ensures found { 1 < m → gcd a m ≡ 1 → result.1 ≡ true }
{
    mod_inverse_u32(a, m)
}""",
        ("numbers",),
        ghosts=("from native.Gcd use gcd",),
    ),
    "ipaddr": Library(
        "Read and write IP addresses, and tell which are globally reachable",
        "use stack_ipaddr::{Address, Network, is_global, read_address, unmapped};",
        """/// The address to connect to, if a DNS lookup gave `found`. None if a server must not connect to it, because it is not
/// globally reachable or is in one of the networks in the list.
///
/// Connect to the address that you get, and not to the name: a second lookup can give another one. Ask for every address
/// that you may use, and do all of it again for each redirect.
///
/// The registries call the networks in the list global, but they lead inside: the first at Azure, the others at Google
/// Cloud. The list is not complete. Add the public networks of your own, and the prefix of your own NAT64 if you have one.
/// The prover compares the list in the contract with the numbers in the code.
#[total]
pub fn address_to_connect(found: Address) -> Option<Address>
    ensures global {
        (to : ipaddr_types.Address) → result ≡ Some to → (to ≡ ipaddr_spec.unmapped found) × (ipaddr_spec.global to ≡ true)
    }
    ensures exact {
        (to : ipaddr_types.Address) → result ≡ Some to
            ↔ (to ≡ ipaddr_spec.unmapped found) × (ipaddr_spec.global to ≡ true)
                × Each (λ (network : ipaddr_types.Address × ℕ). (ipaddr_spec.Contains network.0 network.1 to → ⊥)
                        × (ipaddr_spec.Contains (ipaddr_types.V6 (ipaddr_spec.ip6 [ 0x64, 0xff9b ])) 96 to
                            → ipaddr_spec.Contains network.0 network.1 (ipaddr_types.V4 (ipaddr_spec.value to % 2 ^ 32))
                            → ⊥))
                    [ (ipaddr_types.V4 (ipaddr_spec.ip 168 63 129 16), 32),
                        (ipaddr_types.V4 (ipaddr_spec.ip 199 36 153 4), 30),
                        (ipaddr_types.V4 (ipaddr_spec.ip 199 36 153 8), 30),
                        (ipaddr_types.V6 (ipaddr_spec.ip6 [ 0x2600, 0x2d00, 2, 0x1000 ]), 56),
                        (ipaddr_types.V6 (ipaddr_spec.ip6 [ 0x2600, 0x2d00, 2, 0x2000 ]), 56) ]
    }
{
    let to = unmapped(found);
    let allowed = is_global(to)
        && outside(Address::V4(0xa83f_8110), 32, to)
        && outside(Address::V4(0xc724_9904), 30, to)
        && outside(Address::V4(0xc724_9908), 30, to)
        && outside(Address::V6(0x2600_2d00_0002_1000_0000_0000_0000_0000), 56, to)
        && outside(Address::V6(0x2600_2d00_0002_2000_0000_0000_0000_0000), 56, to);
    if allowed { Some(to) } else { None }
}

/// The same for an address as text. None also if the text is no address: 0177.0.0.1 is refused, because some programs read
/// 127.0.0.1 and others 177.0.0.1.
#[total]
pub fn text_to_connect(text: &[u8]) -> Option<Address>
    ensures global { (to : ipaddr_types.Address) → result ≡ Some to → ipaddr_spec.global to ≡ true }
    ensures read {
        (to : ipaddr_types.Address) → result ≡ Some to
            → (found : ipaddr_types.Address) × ipaddr_spec.IsAddress found text.now × (to ≡ ipaddr_spec.unmapped found)
    }
{
    let found = read_address(text)?;
    let to = address_to_connect(found)?;
    prove! { to ≡ ipaddr_spec.unmapped found };
    Some(to)
}

/// Whether an address is outside of a network. NAT64 takes 64:ff9b::a.b.c.d to a.b.c.d, so that has to be outside too.
#[total]
fn outside(start: Address, length: u8, to: Address) -> bool
    requires { ipaddr_spec.IsNetwork start length }
    ensures exact {
        result ≡ true
            ↔ (ipaddr_spec.Contains start length to → ⊥)
                × (ipaddr_spec.Contains (ipaddr_types.V6 (ipaddr_spec.ip6 [ 0x64, 0xff9b ])) 96 to
                    → ipaddr_spec.Contains start length (ipaddr_types.V4 (ipaddr_spec.value to % 2 ^ 32)) → ⊥)
    }
{
    let Some(network) = Network::new(start, length) else { return false; };
    if let Address::V6(a) = to {
        if a >> 32 == 0x64_ff9b_0000_0000_0000_0000 && network.contains(Address::V4((a % 0x1_0000_0000) as u32)) {
            return false;
        }
    }
    !network.contains(to)
}""",
        ("hex",),
        ghosts=("from Rattle.core.specs.Sequences.Array use Each", "use Rattle.stack_ipaddr.specs as ipaddr_spec",
                "use Rattle.stack_ipaddr.types as ipaddr_types"),
    ),
    "json": Library(
        "Read JSON strictly, without copying it",
        "use stack_json::{Lookup, parse};",
        """/// The whole number that an object has under this name. None if the text is not JSON, or if the name is
/// missing or occurs twice, or if its value is no whole number below 2^64.
#[total]
pub fn number_field(text: &[u8], name: &[u8]) -> Option<u64>
    ensures found {
        (number : ℕ) → result ≡ Some number
            → (object value : List ℕ) × (members : List (List ℕ))
                × json_spec.JsonOf 128 object text.now × json_spec.ObjectText 127 members object
                × json_spec.Picks name.now members [ value ] × json_spec.IsNatural value number
    }
{
    let Some(object) = parse(text) else { return None; };
    let Lookup::One(value) = object.get(name) else { return None; };
    value.as_u64()
}""",
        ghosts=("use Rattle.stack_json.specs as json_spec",),
    ),
    "jwk": Library(
        "Find an Ed25519 or P-256 public key in a JSON Web Key Set",
        "use stack_jwk::find_ed25519;",
        """/// The public key with this key id in the key set that a login server publishes. Keys of other types are
/// passed over. None if no Ed25519 key has the key id, if two have it, or if the one is not fit for checking
/// signatures. For tokens with ES256, `find_p256` in `stack_jwk` finds a P-256 key in the same way.
/// Get the set over HTTPS, from an address in your own configuration.
#[total]
pub fn server_key(key_set: &[u8], key_id: &[u8]) -> Option<[u8; 32]>
    ensures found { (key : List ℕ) → result ≡ Some key → jwk_spec.KeyFor key_set.now key_id.now key }
    ensures complete { (key : List ℕ) → jwk_spec.KeyFor key_set.now key_id.now key → result ≡ Some key }
{
    match find_ed25519(key_set, key_id) {
        Ok(key) => Some(key),
        Err(_) => None,
    }
}""",
        ("json", "jws", "jwt", "p256", "sha256"),
        ghosts=("use Rattle.stack_jwk.specs as jwk_spec",),
    ),
    "jws": Library(
        "Make and check signed tokens in the compact form of JWS",
        "use stack_jws::{HS256_JWT, verify_hs256 as verify_token};",
        """/// Check a token with the header {"alg":"HS256","typ":"JWT"}, and write its payload at the start of
/// `payload`. The function picks the algorithm, never the token. Nothing here reads the payload, so check
/// its expiry and its audience yourself, or use `stack_jwt`.
#[total]
pub fn token_payload(key: &[u8], token: &[u8], payload: &mut [u8]) -> Option<usize>
    ensures signed {
        (size : ℕ) → result ≡ Some size
            → (size ≤ length payload.old)
                × jws_spec.HS256 key.now (bytes "{\\"alg\\":\\"HS256\\",\\"typ\\":\\"JWT\\"}") (take size payload.new) token.now
    }
    ensures complete {
        (said : List ℕ) → jws_spec.HS256 key.now (bytes "{\\"alg\\":\\"HS256\\",\\"typ\\":\\"JWT\\"}") said token.now
            → length said ≤ length payload.old
            → (result ≡ Some (length said)) × (take (length said) payload.new ≡ said)
    }
    ensures refused { result ≡ None → payload.new ≡ payload.old }
{
    verify_token(key, &HS256_JWT, token, payload)
}""",
        ("ed25519", "hmac", "p256", "p256ct", "p256sign", "sha256"),
        ghosts=("from native.List use take", "from text.TextBytes use bytes",
                "use Rattle.stack_jws.specs as jws_spec"),
    ),
    "jwt": Library(
        "Check JSON Web Tokens: signature, header, dates, issuer and audience",
        "use stack_jwt::{Claims, Policy, verify_hs256 as verify_jwt};",
        """/// Check a token from this issuer for this audience. `now` is the time in seconds since 1970. What comes
/// back is signed with the key and has not expired. Its payload is the first `length` bytes of `payload`.
#[total]
pub fn live_token(
    key: &[u8], token: &[u8], issuer: &[u8], audience: &[u8], now: u64, payload: &mut [u8],
) -> Option<Claims>
    ensures accepted {
        (claims : jwt_types.Claims) → result ≡ Some claims
            → (policy : jwt_types.Policy)
                × (policy.issuer ≡ Some issuer) × (policy.audience ≡ Some audience)
                × jwt_spec.AcceptedHS256 key.now token.now policy now (take claims.length payload.new) claims
    }
    ensures live {
        (claims : jwt_types.Claims) → result ≡ Some claims
            → (expiry : ℕ) × (claims.expires ≡ Some expiry) × (now < expiry)
    }
{
    let policy = Policy::new(Some(issuer), Some(audience));
    match verify_jwt(key, token, &policy, now, payload) {
        Ok(claims) => Some(claims),
        Err(_) => None,
    }
}""",
        ("hmac", "json", "jws"),
        ghosts=("from native.List use take", "use Rattle.stack_jwt.specs as jwt_spec",
                "use Rattle.stack_jwt.types as jwt_types"),
    ),
    "linear": Library(
        "Compute vector products, squared lengths and unit directions",
        "use stack_linear::normalize2_f32;",
        """/// Return a unit direction or the zero vector for invalid input.
#[total]
pub fn direction(x: f32, y: f32) -> (f32, f32)
    ensures invalid { valid2 x y ≡ false → result.0 ≡ zero × result.1 ≡ zero }
    ensures first { valid2 x y ≡ true → canonicalize result.0 ≡ component x (dot2 x y x y) }
    ensures second { valid2 x y ≡ true → canonicalize result.1 ≡ component y (dot2 x y x y) }
{
    normalize2_f32((x, y))
}""",
        ("math",),
    ),
    "localgate": Library(
        "Decide whether a request from a browser may reach a local server",
        "use stack_localgate::{Policy as GatePolicy, Refusal as GateRefusal, Request as GateRequest};\n"
        "use stack_localgate::{Scheme as GateScheme, admit};",
        """/// The HTTP status for a request to a server on this computer, such as an MCP server. 200 means to go on. Any other
/// status is the answer, and then the program must do nothing else for this request.
///
/// It is for a server that clients reach by http at `localhost`, `127.0.0.1` or `[::1]` on this port. It stops web pages
/// of other sites, also with DNS rebinding. This is what your program has to do:
///
/// - Listen on 127.0.0.1 or ::1, and never on 0.0.0.0.
/// - Ask for a token too. A program that is not a browser can write any header.
/// - Call this for every request on every path, before anything else: also for OPTIONS, and before you accept a WebSocket.
/// - Give all values of each header, one item for each line: `hosts` from Host, `origins` from Origin and `sites` from
///   Sec-Fetch-Site. If a header is not there, its list is empty.
/// - If there is a proxy in front, it has to pass Host on unchanged. Then `port` is the one outside.
#[total]
pub fn local_status(port: u16, hosts: &[&[u8]], origins: &[&[u8]], sites: &[&[u8]]) -> u16
    ensures exact {
        let policy = gate_local.local_policy port in
        let request : gate_types.Request = record { hosts = hosts; origins = origins; sites = sites } in
            (result ≡ 200 ↔ gate_spec.Admitted policy request)
                × (result ≡ 400 ↔ gate_spec.Reason gate_types.NoHost policy request
                    ⊎ gate_spec.Reason gate_types.ManyHosts policy request)
                × (result ≡ 500 ↔ gate_spec.Reason gate_types.BadPolicy policy request)
                × ((result ≡ 200) ⊎ (result ≡ 400) ⊎ (result ≡ 403) ⊎ (result ≡ 500))
    }
{
    local_status_with(port, &[], hosts, origins, sites)
}

/// The same, if pages of other sites may call the server too. `pages` are their origins, as a browser writes them, such as
/// `https://app.example` or `http://localhost:5173`. Write this list yourself, and never take it from a request.
///
/// The status is 500 for every request if `port` is 0 or an entry has another form, such as a slash at the end or a `*`. So
/// try one request when the server starts. To let such a page read an answer, send `Access-Control-Allow-Origin` with its
/// origin, and only after 200.
#[total]
pub fn local_status_with(
    port: u16, pages: &[&[u8]], hosts: &[&[u8]], origins: &[&[u8]], sites: &[&[u8]],
) -> u16
    ensures exact {
        let policy : gate_types.Policy = record {
            scheme = gate_types.Http; port = port; names = record { now = gate_spec.local_names }; origins = pages;
            origin_required = false
        } in
        let request : gate_types.Request = record { hosts = hosts; origins = origins; sites = sites } in
            (result ≡ 200 ↔ gate_spec.Admitted policy request)
                × (result ≡ 400 ↔ gate_spec.Reason gate_types.NoHost policy request
                    ⊎ gate_spec.Reason gate_types.ManyHosts policy request)
                × (result ≡ 500 ↔ gate_spec.Reason gate_types.BadPolicy policy request)
                × ((result ≡ 200) ⊎ (result ≡ 400) ⊎ (result ≡ 403) ⊎ (result ≡ 500))
    }
{
    let policy = GatePolicy {
        scheme: GateScheme::Http, port, names: &[b"localhost", b"127.0.0.1", b"[::1]"], origins: pages,
        origin_required: false,
    };
    match admit(&policy, &GateRequest { hosts, origins, sites }) {
        Ok(()) => 200,
        Err(GateRefusal::NoHost) => 400,
        Err(GateRefusal::ManyHosts) => 400,
        // Your own mistake: the port or an entry of `pages`.
        Err(GateRefusal::BadPolicy) => 500,
        Err(_) => 403,
    }
}""",
        ghosts=("use Rattle.stack_localgate.specs as gate_spec",
                "use Rattle.stack_localgate.specs.Lemmas.Local as gate_local",
                "use Rattle.stack_localgate.types as gate_types"),
    ),
    "math": Library(
        "Compute reciprocal square roots with explicit floating-point rules",
        "use stack_math::rsqrt_f32;",
        """/// Return the reciprocal length from a squared length.
#[total]
pub fn inverse_length(squared: f32) -> f32
    ensures ieee { canonicalize result ≡ reciprocal binary32 (sqrt binary32 (canonicalize squared)) }
{
    rsqrt_f32(squared)
}""",
    ),
    "matrix": Library(
        "Apply and compose 2 by 2 transforms, transpose matrices and find determinants",
        "use stack_matrix::transpose2_f32;",
        """/// Convert two column vectors into one row-major transform.
#[total]
pub fn from_axes(horizontal: (f32, f32), vertical: (f32, f32)) -> (f32, f32, f32, f32)
    ensures rows { result ≡ (horizontal.0, vertical.0, horizontal.1, vertical.1) }
{
    transpose2_f32((horizontal.0, horizontal.1, vertical.0, vertical.1))
}""",
        ("linear",),
    ),
    "mcpmeta": Library(
        "Find the right authorization server of an MCP server or another OAuth resource",
        "use stack_mcpmeta::{Endpoint as ServerEndpoint, Iss as Sender, ResourceRefusal, ServerRefusal};\n"
        "use stack_mcpmeta::{check_iss, check_server, read_endpoint, read_resource};",
        """/// Read the first authorization server in the metadata of a protected resource, such as an MCP server. It is written at the
/// start of `issuer`, and this gives its length. The library is not audited, no independent review.
///
/// `asked` is the URL that your request went to, or its origin if you fetched the document that belongs to the origin.
/// `resource` in the document has to be the same text. After an error use nothing in `issuer`, and stop.
///
/// This fetches nothing. When you do, follow no redirect, keep away from addresses inside your own network, and take only
/// the status 200 with `application/json`. `read_challenge` and `resource_metadata_url` of the library give the URL of this
/// document, and `discovery` and `server_metadata_url` the ones to try for the next.
#[total]
pub fn named_server(document: &[u8], asked: &[u8], issuer: &mut [u8]) -> Result<usize, ResourceRefusal>
    ensures exact { mcpmeta_spec.AtResource document.now asked.now 0 issuer.old issuer.new result }
    ensures fits { (size : ℕ) → result ≡ Ok size → size ≤ length issuer.new }
    ensures kept {
        (why : mcpmeta_types.ResourceRefusal) → result ≡ Err why → mcpmeta_spec.keeps why ≡ true → issuer.new ≡ issuer.old
    }
{
    read_resource(document, asked, 0, issuer)
}

/// What the metadata of an authorization server gives.
#[derive(Copy, Clone, PartialEq, Eq)]
#[total]
pub struct SignIn {
    /// The server promises to send `iss` with each response.
    pub promised: bool,
    /// The length of the URL in `page`.
    pub page: usize,
    /// The length of the URL in `token`.
    pub token: usize,
}

/// Why there is no sign-in. Show the person which part is wrong, and no text from the document.
#[derive(Copy, Clone, PartialEq)]
#[total]
pub enum NoSignIn {
    /// The document is not for this issuer, or the server does not support PKCE.
    BadServer(ServerRefusal),
    /// The URL of the page is missing or wrong.
    BadPage(ServerRefusal),
    /// The token URL is missing or wrong.
    BadToken(ServerRefusal),
}

/// Check the metadata of the authorization server, and read two URLs: `page`, where the person signs in, and `token`, where
/// the code goes. `issuer` is what `named_server` gave, and never what this document says itself. After an error use nothing
/// in `page` and `token`, and stop: do not guess the URLs, and do not try the next place.
///
/// Before you open the browser:
///
/// - Show the person the host of the issuer and the host of `page`. The MCP server has picked them.
/// - Make a fresh random `state` and a PKCE verifier, and send `resource` with the URL that your requests go to.
/// - Store with `state`: the issuer, `promised`, the verifier, the token URL, the client ID, the redirect URI and the resource.
/// - Start the browser with the URL as one argument, and never through a shell.
#[total]
pub fn sign_in_at(document: &[u8], issuer: &[u8], page: &mut [u8], token: &mut [u8]) -> Result<SignIn, NoSignIn>
    ensures right {
        (it : types.SignIn) → result ≡ Ok it
            → mcpmeta_spec.AtServer document.now issuer.now (Ok it.promised)
                × mcpmeta_spec.AtEndpoint document.now issuer.now mcpmeta_types.Authorization page.old page.new (Ok it.page)
                × mcpmeta_spec.AtEndpoint document.now issuer.now mcpmeta_types.TokenEndpoint token.old token.new (Ok it.token)
    }
    ensures fits { (it : types.SignIn) → result ≡ Ok it → (it.page ≤ length page.new) × (it.token ≤ length token.new) }
    ensures bad_server {
        (why : mcpmeta_types.ServerRefusal) → result ≡ Err (types.BadServer why)
            → mcpmeta_spec.AtServer document.now issuer.now (Err why) × (page.new ≡ page.old) × (token.new ≡ token.old)
    }
    ensures bad_page {
        (why : mcpmeta_types.ServerRefusal) → result ≡ Err (types.BadPage why)
            → ((promised : Bool) × mcpmeta_spec.AtServer document.now issuer.now (Ok promised))
                × mcpmeta_spec.AtEndpoint document.now issuer.now mcpmeta_types.Authorization page.old page.new (Err why)
                × (mcpmeta_spec.server_keeps why ≡ true → page.new ≡ page.old) × (token.new ≡ token.old)
    }
    ensures bad_token {
        (why : mcpmeta_types.ServerRefusal) → result ≡ Err (types.BadToken why)
            → ((promised : Bool) × mcpmeta_spec.AtServer document.now issuer.now (Ok promised))
                × ((size : ℕ) × mcpmeta_spec.AtEndpoint document.now issuer.now mcpmeta_types.Authorization page.old page.new (Ok size))
                × mcpmeta_spec.AtEndpoint document.now issuer.now mcpmeta_types.TokenEndpoint token.old token.new (Err why)
                × (mcpmeta_spec.server_keeps why ≡ true → token.new ≡ token.old)
    }
{
    let promised = match check_server(document, issuer) {
        Ok(promised) => promised,
        Err(why) => return Err(NoSignIn::BadServer(why)),
    };
    let page = match read_endpoint(document, issuer, ServerEndpoint::Authorization, page) {
        Ok(size) => size,
        Err(why) => return Err(NoSignIn::BadPage(why)),
    };
    match read_endpoint(document, issuer, ServerEndpoint::TokenEndpoint, token) {
        Ok(token) => Ok(SignIn { promised, page, token }),
        Err(why) => Err(NoSignIn::BadToken(why)),
    }
}

/// Whether an authorization response comes from the server that the person was sent to. If not, use nothing of it, and do not
/// show its error text. Call this for a response that reports an error too.
///
/// Look up what you stored by the `state` of the response, and take it out, so that it works once. Refuse a response whose
/// `state` you do not know. `issuer` and `promised` come from there. `iss` has every `iss` of the response, decoded once.
///
/// `own_redirect` is for a server that sends no `iss` and has not promised one. It is true only if this redirect URI belongs
/// to this issuer alone and nobody else can register a client with it. If you are not sure, give false. Then such a server is
/// refused.
///
/// After true, send the code to the token URL that you stored, and follow no redirect. Keep what you get under the right key:
///
/// - Access tokens by issuer and resource together. Send each only to its own resource. Any MCP server can name an honest
///   issuer, and by issuer alone it would get the token for somebody else.
/// - The client ID, the client secret and refresh tokens by issuer.
#[total]
pub fn response_accepted(issuer: &[u8], promised: bool, own_redirect: bool, iss: &[&[u8]]) -> bool
    ensures exact {
        result ≡ true
            ↔ mcpmeta_spec.AtIss issuer.now promised iss.now (Ok mcpmeta_types.Same)
                ⊎ ((own_redirect ≡ true) × mcpmeta_spec.AtIss issuer.now promised iss.now (Ok mcpmeta_types.NotSent))
    }
{
    match check_iss(issuer, promised, iss) {
        Ok(Sender::Same) => true,
        Ok(Sender::NotSent) => own_redirect,
        Err(_) => false,
    }
}""",
        ("hex", "json", "weburl"),
        ghosts=("use Rattle.stack_mcpmeta.specs as mcpmeta_spec", "use Rattle.stack_mcpmeta.types as mcpmeta_types"),
        rules=("from Rattle.core.specs.Lemmas.Auto use with_elements",),
    ),
    "merkle": Library(
        "Check that an entry is in a public log, and that the log only grew",
        "use stack_merkle::{leaf_hash, verify_inclusion};",
        """/// Is this entry number `index` of the log with this size and root? If the answer is ever wrong, the
/// contract gives two different strings with the same SHA-256.
#[total]
pub fn entry_in_log(entry: &[u8], index: u64, size: u64, path: &[u8], root: &[u8; 32]) -> bool
    ensures sound {
        (D : List (List ℕ)) → length D ≡ size → root.now ≡ merkle_spec.MTH D → result ≡ true
            → merkle_spec.Included D index (merkle_spec.leaf_hash entry.now) ⊎ merkle_spec.Collision
    }
{
    verify_inclusion(&leaf_hash(entry), index, size, path, root)
}""",
        ("sha256", "tagcmp"),
        ghosts=("use Rattle.stack_merkle.specs as merkle_spec",),
    ),
    "minisig": Library(
        "Check minisign signatures and sign files",
        "use stack_minisig::{parse_key, parse_signature, verify_hashed};",
        """/// Approve a download from its public key, its .minisig file and its BLAKE2b-512 hash.
#[total]
pub fn download_approved(key_text: &[u8], signature_text: &[u8], digest: &[u8; 64]) -> bool
    ensures approved {
        result ≡ true →
            (key : MinisigKey) × (signature : MinisigSignature)
                × minisig_spec.IsKey key_text.now key
                × minisig_spec.IsSignature signature_text.now signature
                × minisig_spec.Verified key signature digest.now
    }
{
    let Some(key) = parse_key(key_text) else { return false; };
    let Some(signature) = parse_signature(signature_text) else { return false; };
    verify_hashed(&key, &signature, digest)
}""",
        ("base64", "blake2b", "ed25519", "scrypt", "tagcmp"),
        ghosts=("use Rattle.stack_minisig.specs as minisig_spec",
                "from Rattle.stack_minisig.types use Key as MinisigKey, Signature as MinisigSignature"),
    ),
    "mldsa": Library(
        "Check post-quantum signatures with ML-DSA",
        "use stack_mldsa::verify as verify_mldsa;",
        """/// Is this an ML-DSA-44 signature of the message by this key, with an empty context? True is always the answer
/// of FIPS 204. Two loops of the standard have no limit, and here they have one. If they need more, the answer
/// is false.
#[total]
pub fn mldsa_signed(key: &[u8; 1312], message: &[u8], signature: &[u8; 2420]) -> bool
    ensures sound { result ≡ true → mldsa_spec.Verify mldsa_spec.ML-DSA-44 key.now message.now signature.now [] }
    ensures complete {
        mldsa_spec.Finishes mldsa_spec.ML-DSA-44 1008 272 key.now signature.now
            → mldsa_spec.Verify mldsa_spec.ML-DSA-44 key.now message.now signature.now [] → result ≡ true
    }
{
    verify_mldsa(key, message, &[], signature)
}""",
        ("sha3",),
        ghosts=("use Rattle.stack_mldsa.specs as mldsa_spec",),
    ),
    "mlkem": Library(
        "Agree on a shared key with ML-KEM-768",
        "use stack_mlkem::{decapsulate as open_mlkem, encapsulate as make_mlkem, keygen as mlkem_keygen};",
        """/// ML-KEM-768 of FIPS 203, in three steps. Use it together with X25519 and not alone: `stack_xwing` does that.
/// First, one side makes a key pair, publishes `public` and keeps `secret`. `d` and `z` must be fresh random bytes
/// from a generator that is approved for keys. Whoever knows them knows the key. If the answer is false, which is
/// very rare, try again with new ones.
#[total]
pub fn mlkem_key_pair(d: &[u8; 32], z: &[u8; 32], public: &mut [u8; 1184], secret: &mut [u8; 2400]) -> bool
    ensures made { result ≡ true → mlkem_spec.KeyGen_internal 1008 d.now z.now ≡ some (public.new, secret.new) }
    ensures kept { result ≡ false → public.new ≡ public.old × secret.new ≡ secret.old }
{
    mlkem_keygen(d, z, public, secret)
}

/// Then the other side makes a shared key and sends `ciphertext`. `random` must be fresh for each call, from such
/// a generator, and secret. None means that the public key cannot be used.
#[total]
pub fn mlkem_send(public: &[u8; 1184], random: &[u8; 32], ciphertext: &mut [u8; 1088]) -> Option<[u8; 32]>
    ensures shared {
        (key : List ℕ) → result ≡ Some key
            → mlkem_spec.EncapsulationKeyCheck public.now
                × mlkem_spec.Encaps_internal 1008 public.now random.now ≡ some (key, ciphertext.new)
    }
    ensures kept { result ≡ None → ciphertext.new ≡ ciphertext.old }
{
    make_mlkem(public, random, ciphertext)
}

/// Last, the first side finds the same key. A changed ciphertext gives another key, and nothing here reports it.
/// The two sides notice when the first message under the key does not open.
#[total]
pub fn mlkem_receive(secret: &[u8; 2400], ciphertext: &[u8; 1088]) -> Option<[u8; 32]>
    ensures shared {
        (key : List ℕ) → result ≡ Some key
            → mlkem_spec.DecapsulationKeyCheck secret.now
                × mlkem_spec.Decaps_internal 1008 secret.now ciphertext.now ≡ some key
    }
{
    open_mlkem(secret, ciphertext)
}""",
        ("sha3", "tagcmp"),
        ghosts=("from std.Option use some", "use Rattle.stack_mlkem.specs as mlkem_spec"),
    ),
    "numbers": Library(
        "Compute gcd and lcm, and import lemmas about them",
        "use stack_numbers::gcd_u64;",
        """/// The largest square tile that covers a floor with no cuts.
#[total]
pub fn largest_tile(width: u64, height: u64) -> u64
    ensures { result ≡ gcd width height }
{
    gcd_u64(width, height)
}""",
        ghosts=("from native.Gcd use gcd",),
    ),
    "otp": Library(
        "Make and check the login codes of authenticator apps",
        "use stack_otp::{Hash, verify_totp};",
        """/// Check a six-digit login code. Store the returned step and pass it as `last_used` the next time, so
/// that no step passes twice. Limit the attempts: this function does not count them.
#[total]
pub fn login_step(key: &[u8], code: u32, unix_time: u64, last_used: Option<u64>) -> Option<u64>
    ensures right { (n : ℕ) → result ≡ Some n → otp_codes.hotp Sha1 key.now n 6 ≡ code }
    ensures fresh { (n : ℕ) → result ≡ Some n → otp_checks.After last_used n }
{
    verify_totp(Hash::Sha1, key, code, unix_time, 30, 6, 1, last_used)
}""",
        ("hmac", "sha256"),
        ghosts=("use Rattle.stack_otp.specs.Codes as otp_codes",
                "use Rattle.stack_otp.specs.Verify as otp_checks",
                "from Rattle.stack_otp.types use Sha1"),
    ),
    "p256": Library(
        "Check ECDSA P-256 signatures",
        "use stack_p256::verify as verify_p256;",
        """/// Is this an ES256 signature of the message by this key? That is ECDSA on P-256 with SHA-256. The key is
/// x and then y, and the signature is r and then s. A key that is not a point of the curve gives false.
/// A signature is not unique: (r, n - s) is right too, so do not use one as an identifier.
#[total]
pub fn es256_signed(key: &[u8; 64], message: &[u8], signature: &[u8; 64]) -> bool
    ensures exact { result ≡ p256_spec.verify key.now message.now signature.now }
{
    verify_p256(key, message, signature)
}""",
        ("numbers", "sha256"),
        ghosts=("use Rattle.stack_p256.specs as p256_spec",),
    ),
    "p256ct": Library(
        "Multiply points of P-256 by a secret number, a building block for p256dh and p256sign",
        "use stack_p256ct::{in_range as p256_in_range, read_number as read_p256_number};",
        """/// Can these 32 random bytes be a secret key of P-256? They have to stand for a number from 1 to n - 1, the highest
/// byte first. If not, draw 32 new ones, and do not change or reduce these. This sees only the range, and not whether
/// the bytes are random.
///
/// `stack_p256ct` is a building block, and most programs should not call it. To sign take `stack_p256sign`, and to agree
/// on a key `stack_p256dh`. Both look at the range themselves.
#[total]
pub fn usable_secret(random: &[u8; 32]) -> bool
    ensures exact { result ≡ p256ct_spec.in_range (p256ct_spec.number random.now) }
{
    p256_in_range(&read_p256_number(random, 0))
}""",
        ("p256",),
        ghosts=("use Rattle.stack_p256ct.specs as p256ct_spec",),
    ),
    "p256dh": Library(
        "Agree on a shared secret with P-256",
        "use stack_p256dh::shared_secret as p256_shared_secret;",
        """/// The two keys of one end of a connection, from a key exchange on P-256: the first for what it sends, and the second
/// for what it receives. Both ends call this, each with its own secret and the public key of the other. What one end
/// sends with is then what the other receives with.
///
/// For each connection, each end draws 32 new random bytes as its secret, sends the other its public key, which
/// `stack_p256sign::public_key` makes, and then forgets the secret. The same two secrets give the same keys again, and
/// then a nonce that starts again at 0 is used twice.
///
/// This does not say who is at the other end: somebody in the middle can exchange keys with both. Make sure that
/// `their_key` belongs to the right one, by a signature for example, before you send anything that matters. If the
/// result is None, stop. Your own key as `their_key` gives None too, because both directions would then have one key.
#[total]
pub fn session_keys(my_secret: &[u8; 32], their_key: &[u8; 64]) -> Option<([u8; 32], [u8; 32])>
    ensures keys {
        (sends receives : List ℕ) → result ≡ Some (sends, receives)
            → (my_key shared : List ℕ) × (p256sign_spec.public_key my_secret.now ≡ Some my_key)
                × (p256dh_spec.shared_secret my_secret.now their_key.now ≡ Some shared)
                × (sends ≡ hkdf_spec.expand (hkdf_spec.extract [] shared)
                    (bytes "shop.example chat v1" ++ my_key ++ their_key.now) 32)
                × (receives ≡ hkdf_spec.expand (hkdf_spec.extract [] shared)
                    (bytes "shop.example chat v1" ++ their_key.now ++ my_key) 32)
    }
    ensures other_end {
        (sends receives my_key their_secret : List ℕ) → result ≡ Some (sends, receives)
            → p256sign_spec.public_key my_secret.now ≡ Some my_key
            → p256sign_spec.public_key their_secret ≡ Some their_key.now
            → (shared : List ℕ) × (p256dh_spec.shared_secret their_secret my_key ≡ Some shared)
                × (receives ≡ hkdf_spec.expand (hkdf_spec.extract [] shared)
                    (bytes "shop.example chat v1" ++ their_key.now ++ my_key) 32)
                × (sends ≡ hkdf_spec.expand (hkdf_spec.extract [] shared)
                    (bytes "shop.example chat v1" ++ my_key ++ their_key.now) 32)
    }
    ensures not_own { result ≢ None → p256sign_spec.public_key my_secret.now ≢ Some their_key.now }
    ensures refused {
        result ≡ None → (p256sign_spec.public_key my_secret.now ≡ None)
            ⊎ (p256sign_spec.public_key my_secret.now ≡ Some their_key.now)
            ⊎ (p256dh_spec.shared_secret my_secret.now their_key.now ≡ None)
    }
{
    let Some(my_key) = stack_p256sign::public_key(my_secret) else { return None; };
    if my_key == *their_key {
        return None;
    }
    // The shared secret is not a key. Only what HKDF makes of it is used.
    let Some(shared) = p256_shared_secret(my_secret, their_key) else { return None; };
    let prk = stack_hkdf::extract(&[], &shared);
    // The name of the protocol, the key of the end that sends, and the key of the end that receives. Put the name of
    // your own protocol here and in the contract.
    let mut info = [0u8; 148];
    info[..20].copy_from_slice(b"shop.example chat v1");
    info[20..84].copy_from_slice(&my_key);
    info[84..].copy_from_slice(their_key);
    prove! { info ≡ bytes "shop.example chat v1" ++ my_key ++ their_key.now };
    let mut sends = [0u8; 32];
    stack_hkdf::expand(&prk, &info, &mut sends);
    info[20..84].copy_from_slice(their_key);
    info[84..].copy_from_slice(&my_key);
    prove! { info ≡ bytes "shop.example chat v1" ++ their_key.now ++ my_key };
    let mut receives = [0u8; 32];
    stack_hkdf::expand(&prk, &info, &mut receives);
    Some((sends, receives))
}""",
        ("p256", "p256ct", "p256sign"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_hkdf.specs as hkdf_spec",
                "use Rattle.stack_p256dh.specs as p256dh_spec", "use Rattle.stack_p256sign.specs as p256sign_spec"),
        rules=("from Rattle.core.specs.Lemmas.Auto use with_elements",
               "from Rattle.stack_p256dh.specs.Lemmas.Agreement use same-secret"),
    ),
    "p256sign": Library(
        "Sign with ECDSA P-256, and make the public key of a secret",
        "use stack_p256sign::sign as sign_p256;",
        """/// Sign a receipt with ECDSA on P-256 and SHA-256, which is ES256. `stored_key` is the public key that you stored when
/// you made the secret from random bytes. The signature is checked with it before you get it.
///
/// If the result is None, send nothing. A signature with a computing fault in it can give the secret away. A proof
/// cannot see such a fault, so keep the check, also where the prover would let you take it out.
///
/// The secret signs receipts and nothing else. Otherwise somebody can get another text signed that reads as a receipt.
/// A signature is r and then s, and (r, n - s) is right too, so do not use one as an identifier.
#[total]
pub fn signed_receipt(secret: &[u8; 32], stored_key: &[u8; 64], receipt: &[u8]) -> Option<[u8; 64]>
    ensures checked {
        (signature : List ℕ) → result ≡ Some signature
            → (p256_spec.verify stored_key.now receipt.now signature ≡ true)
                × (p256sign_spec.sign secret.now receipt.now ≡ Some signature)
    }
    ensures refused {
        result ≡ None → p256sign_spec.public_key secret.now ≡ Some stored_key.now
            → p256sign_spec.sign secret.now receipt.now ≡ None
    }
{
    let Some(signature) = sign_p256(secret, receipt) else { return None; };
    if !verify_p256(stored_key, receipt, &signature) {
        return None;
    }
    Some(signature)
}""",
        ("hmac", "p256", "p256ct", "sha256"),
        ghosts=("use Rattle.stack_p256.specs as p256_spec", "use Rattle.stack_p256sign.specs as p256sign_spec"),
        rules=("from Rattle.stack_p256sign.specs.Lemmas.Accepted use accepted",),
    ),
    "paseto": Library(
        "Make and check PASETO version 4 tokens",
        "use stack_paseto::{PublicKey as PasetoKey, verify_public as verify_paseto};",
        """/// Check a `v4.public` token. If it is right, its message is the first bytes of `out`, as many as the result says.
/// `footer` and `implicit` are the footer and the implicit assertion that you expect, or empty. A token with
/// others is refused.
///
/// The message is only bytes here. You still have to read it, and check when it expires (`exp`, `nbf`), whom it
/// is for (`aud`) and who issued it (`iss`).
///
/// It works for up to 3982 bytes of message, footer and implicit assertion together. For more, make `work` longer.
#[total]
pub fn paseto_message(
    key: &[u8; 32], token: &[u8], footer: &[u8], implicit: &[u8], out: &mut [u8],
) -> Option<usize>
    ensures accepted {
        (size : ℕ) → result ≡ Some size
            → (size ≤ length out.old)
                × paseto_spec.Public key.now footer.now implicit.now (take size out.new) token.now
    }
    ensures refused {
        result ≡ None → (message : List ℕ) → length message ≤ length out.old
            → length message + length footer.now + length implicit.now ≤ 3982
            → paseto_spec.Public key.now footer.now implicit.now message token.now → ⊥
    }
    ensures kept { result ≡ None → out.new ≡ out.old }
{
    let mut work = [0u8; 4096];
    verify_paseto(&PasetoKey::from_bytes(*key), token, footer, implicit, &mut work, out)
}""",
        ("blake2b", "chacha20", "ed25519", "jws", "tagcmp"),
        ghosts=("from native.List use take", "use Rattle.stack_paseto.specs as paseto_spec"),
    ),
    "passkey": Library(
        "Check a passkey login on the server",
        "use stack_passkey::{Login, Policy as PasskeyPolicy, decode_cose_key, verify as verify_passkey};",
        """/// Check a passkey login. `key` is the public key from registration, in its COSE form. `challenge` is the
/// random bytes that you sent for this login. Accept them once. `stored_count` is the sign count from the last
/// login, or from the registration. After a login, store the new one. Whose key this is, is left to you.
///
/// `stack_enroll` checks a registration. The key that it gives is decoded already, so pass that one to `verify` of
/// `stack_passkey`, without `decode_cose_key`.
#[total]
pub fn passkey_login(
    key: &[u8], rp_id: &[u8], origin: &[u8], challenge: &[u8], stored_count: u32, authenticator_data: &[u8],
    client_data: &[u8], signature: &[u8],
) -> Option<Login>
    ensures verified { (login : passkey_types.Login) → result ≡ Some login → login.user_verified ≡ true }
    ensures counted {
        (login : passkey_types.Login) → result ≡ Some login → passkey_spec.Counted stored_count login.sign_count
    }
    ensures accepted {
        (login : passkey_types.Login) → result ≡ Some login
            → (public : passkey_types.PublicKey) × (policy : passkey_types.Policy)
                × (key.now ≡ passkey_spec.cose_of public) × (policy.rp_id ≡ rp_id) × (policy.origin ≡ origin)
                × passkey_spec.Accepted public policy challenge.now stored_count authenticator_data.now
                    client_data.now signature.now
    }
{
    let Some(public) = decode_cose_key(key) else { return None; };
    let policy = PasskeyPolicy::new(rp_id, origin);
    match verify_passkey(&public, &policy, challenge, stored_count, authenticator_data, client_data, signature) {
        Ok(login) => Some(login),
        Err(_) => None,
    }
}""",
        ("ed25519", "json", "jws", "jwt", "p256", "sha256"),
        ghosts=("use Rattle.stack_passkey.specs as passkey_spec",
                "use Rattle.stack_passkey.types as passkey_types"),
    ),
    "phc": Library(
        "Make and check the Argon2id strings of stored passwords",
        "use stack_phc::{Settings, Verdict, verify as verify_password};",
        """/// Is this the password that the stored string was made from? This is only for trying it out: it takes
/// strings with the smallest cost that Argon2id allows, 8 KiB and one pass, and refuses all others. That is
/// far too cheap for real passwords. RFC 9106 recommends four lanes, with 2 GiB and one pass, or with 64 MiB
/// and three.
#[total]
pub fn password_matches(password: &[u8], stored: &[u8], memory: &mut [u64; 1024]) -> bool
    ensures exact {
        result ≡ true
            ↔ phc_spec.Verifies password.now stored.now (record { memory_kib = 8; passes = 1; lanes = 1 }) 1024
    }
{
    let limits = Settings { memory_kib: 8, passes: 1, lanes: 1 };
    match verify_password(password, stored, limits, memory) {
        Verdict::Right => true,
        _ => false,
    }
}""",
        ("argon2", "blake2b", "tagcmp"),
        ghosts=("use Rattle.stack_phc.specs as phc_spec",),
    ),
    "poly1305": Library(
        "Compute a Poly1305 tag under a one-time key",
        "use stack_poly1305::poly1305;",
        """/// The tag of one message under a key that is never used again.
#[total]
pub fn one_time_tag(key: &[u8; 32], message: &[u8]) -> [u8; 16]
    ensures value { result ≡ poly1305_spec.poly1305 key.now message.now }
{
    poly1305(key, message)
}""",
        ghosts=("use Rattle.stack_poly1305.specs as poly1305_spec",),
    ),
    "queue": Library(
        "Push, pop and inspect bytes in a caller-owned circular queue",
        "use stack_queue::pop_byte;",
        """/// Take the oldest byte and return the head and count for the next operation.
#[total]
pub fn take_oldest(data: &[u8], head: usize, used: usize) -> (usize, usize, u8, bool)
    ensures available { head < length data.now → 0 < used → used ≤ length data.now → result.3 ≡ true }
    ensures oldest { result.3 ≡ true → result.2 ≡ get_or data.now head 0 }
    ensures count { result.3 ≡ true → result.1 + 1 ≡ used }
    ensures direct { result.3 ≡ true → head + 1 < length data.now → result.0 ≡ head + 1 }
    ensures wrap { result.3 ≡ true → head + 1 ≡ length data.now → result.0 ≡ 0 }
    ensures kept { result.3 ≡ false → result.0 ≡ head × result.1 ≡ used × result.2 ≡ 0 }
{
    pop_byte(data, head, used)
}""",
    ),
    "rle": Library(
        "Compress and expand byte runs one byte at a time",
        "use stack_rle::next_byte;",
        """/// Read one byte of a run. Keep the record offset and repeat count between calls.
#[total]
pub fn expand_byte(wire: &[u8], cursor: usize, consumed: u8) -> (usize, u8, u8, bool)
    ensures available {
        cursor + 2 ≤ length wire.now → consumed < get_or wire.now cursor 0 → result.3 ≡ true
    }
    ensures value { result.3 ≡ true → result.2 ≡ get_or wire.now (cursor + 1) 0 }
    ensures inside {
        result.3 ≡ true → consumed + 1 < get_or wire.now cursor 0 →
            result.0 ≡ cursor × result.1 ≡ consumed + 1
    }
    ensures boundary {
        result.3 ≡ true → consumed + 1 ≡ get_or wire.now cursor 0 →
            result.0 ≡ cursor + 2 × result.1 ≡ 0
    }
    ensures kept { result.3 ≡ false → result.0 ≡ cursor × result.1 ≡ consumed × result.2 ≡ 0 }
{
    next_byte(wire, cursor, consumed)
}""",
    ),
    "scrypt": Library(
        "Turn a password into a key with scrypt or PBKDF2",
        "use stack_scrypt::scrypt;",
        """/// Derive a 32-byte key from a password. `n` is the cost, a power of two. `memory` needs 256 * (n + 2)
/// words. False means that the cost or the memory was refused, and then `key` is unchanged.
#[total]
pub fn password_key(password: &[u8], salt: &[u8], n: usize, memory: &mut [u32], key: &mut [u8; 32]) -> bool
    ensures value { result ≡ true → key.new ≡ scrypt_spec.scrypt password.now salt.now n 8 1 32 }
    ensures refused { result ≡ false → key.new ≡ key.old }
{
    scrypt(password, salt, n, 8, 1, memory, key)
}""",
        ("hmac", "sha256"),
        ghosts=("use Rattle.stack_scrypt.specs.Defs as scrypt_spec",),
    ),
    "sha256": Library(
        "Hash with SHA-256, whole or in pieces",
        "use stack_sha256::sha256;",
        """/// The SHA-256 digest that identifies a file's bytes.
#[total]
pub fn fingerprint(file: &[u8]) -> [u8; 32]
    ensures value { length file.now < 2 ^ 61 → result ≡ sha256_spec.sha256 file.now }
{
    sha256(file)
}""",
        ghosts=("use Rattle.stack_sha256.specs as sha256_spec",),
    ),
    "sha3": Library(
        "Hash with SHA-3, or draw output of any length with SHAKE",
        "use stack_sha3::sha3_256;",
        """/// The SHA3-256 digest that names a piece of content.
#[total]
pub fn content_name(content: &[u8]) -> [u8; 32]
    ensures value { result ≡ sha3_spec.sha3_256 content.now }
{
    sha3_256(content)
}""",
        ghosts=("use Rattle.stack_sha3.specs as sha3_spec",),
    ),
    "sha512": Library(
        "Hash with SHA-512 or SHA-384, whole or in pieces",
        "use stack_sha512::sha512;",
        """/// The SHA-512 digest of a whole document.
#[total]
pub fn document_digest(document: &[u8]) -> [u8; 64]
    ensures value { result ≡ sha512_spec.sha512 document.now }
{
    sha512(document)
}""",
        ghosts=("use Rattle.stack_sha512.specs as sha512_spec",),
    ),
    "shamir": Library(
        "Split a secret into shares, where too few shares say nothing",
        "use stack_shamir::share;",
        """/// Write the share of a key at point x. Any two shares from different points give the key back.
/// `random` must be 16 fresh random bytes, the same for every share of this key.
#[total]
pub fn key_share(key: &[u8; 16], random: &[u8; 16], x: u8, out: &mut [u8; 16]) -> bool
    ensures accepted { x ≢ 0 → result ≡ true }
    ensures value { result ≡ true → out.new ≡ shamir_spec.share 1 x key.now random.now }
{
    share(key, random, 2, x, out)
}""",
        ghosts=("use Rattle.stack_shamir.specs as shamir_spec",),
    ),
    "siphash": Library(
        "Hash short keys with SipHash under a secret",
        "use stack_siphash::siphash13;",
        """/// Pick a hash-table bucket under a secret key. Zero buckets give bucket zero.
#[total]
pub fn bucket(key: &[u8; 16], name: &[u8], buckets: u64) -> u64
    ensures inside { 0 < buckets → result < buckets }
{
    if buckets == 0 { 0 } else { siphash13(key, name) % buckets }
}""",
    ),
    "slip": Library(
        "Frame serial messages with SLIP and read them back",
        "use stack_slip::stuffed_len;",
        """/// Whether the SLIP-stuffed body of a message fits in a buffer of `room` bytes.
#[total]
pub fn body_fits(message: &[u8], room: usize) -> bool
    ensures fits { result ≡ true → length (slip_spec.stuff message.now) ≤ room }
{
    let (size, known) = stuffed_len(message);
    known && size <= room
}""",
        ghosts=("use Rattle.stack_slip.specs as slip_spec",),
    ),
    "spans": Library(
        "Consume an exact length or preserve the cursor on short input",
        "use stack_spans::take_exact;",
        """/// Reserve four bytes for a header.
#[total]
pub fn header(cursor: u32, size: u32) -> (u32, u32)
    requires { cursor ≤ size }
    ensures short { size < cursor + 4 → result.0 ≡ cursor × result.1 ≡ 0 }
    ensures full { cursor + 4 ≤ size → result.0 ≡ cursor + 4 × result.1 ≡ 4 }
{
    take_exact(cursor, 4, size)
}""",
    ),
    "sshsig": Library(
        "Check and make SSH signatures, as git uses them",
        "use stack_sshsig::verify as verify_ssh;",
        """/// Is this the signature of this Ed25519 key on a git commit? `commit` is the commit object without its
/// `gpgsig` header. `parse_public_key` in `stack_sshsig` reads the key from a line of a .pub file.
#[total]
pub fn commit_signed(key: &[u8; 32], commit: &[u8], signature: &[u8]) -> bool
    ensures exact { result ≡ true ↔ sshsig_spec.Verifies key.now (bytes "git") commit.now signature.now }
{
    verify_ssh(key, b"git", commit, signature)
}""",
        ("base64", "ed25519", "sha256", "sha512"),
        ghosts=("from text.TextBytes use bytes", "use Rattle.stack_sshsig.specs as sshsig_spec"),
    ),
    "tagcmp": Library(
        "Compare tags without an early exit",
        "use stack_tagcmp::equal32;",
        """/// Accept a tag only when all 32 bytes match, with no early exit.
#[total]
pub fn tag_accepted(expected: &[u8; 32], received: &[u8; 32]) -> bool
    ensures exact { result ≡ true ↔ expected.now ≡ received.now }
{
    equal32(expected, received)
}""",
    ),
    "text": Library(
        "Search bounded fields, match a prefix or decode one UTF-8 scalar",
        "use stack_text::find_byte;",
        """/// Find the first comma before the field's exclusive end.
#[total]
pub fn first_comma(data: &[u8], end: usize) -> (usize, bool)
    ensures bounds { result.1 ≡ true → result.0 < end × end ≤ length data.now }
    ensures comma { result.1 ≡ true → get_or data.now result.0 0 ≡ 44 }
    ensures first { result.1 ≡ true → Lacks data.now 44 0 result.0 }
    ensures absent { result.1 ≡ false → end ≤ length data.now → Lacks data.now 44 0 end }
    ensures kept { result.1 ≡ false → result.0 ≡ 0 }
{
    find_byte(data, 0, end, b',')
}""",
    ),
    "varint": Library(
        "Read and write LEB128 variable-length integers",
        "use stack_varint::encoded_len_u32;",
        """/// Reserve space for a number in LEB128 form: one byte up to 127, five at most.
#[total]
pub fn reserve_for(value: u32) -> usize
    ensures small { value < 128 → result ≡ 1 }
    ensures range { 1 ≤ result × result ≤ 5 }
{
    encoded_len_u32(value)
}""",
    ),
    "webhook": Library(
        "Check signed webhooks from GitHub, Stripe and Standard Webhooks",
        "use stack_webhook::verify_github;",
        """/// Did GitHub sign this body with your secret? `header` is the value of `X-Hub-Signature-256`, and `body` is the
/// raw body, before anything parses it.
///
/// GitHub signs no time, so an old webhook is as right as a new one. Remember the values of `X-GitHub-Delivery`
/// to refuse one that comes twice. That header and `X-GitHub-Event` are not signed.
#[total]
pub fn github_signed(secret: &[u8], header: &[u8], body: &[u8]) -> bool
    ensures yes {
        result ≡ true → (0 < length secret.now) × (header.now ≡ webhook_spec.github_text secret.now body.now)
    }
    ensures no { result ≡ false → webhook_spec.GithubRight secret.now header.now body.now → ⊥ }
{
    verify_github(secret, header, body).is_ok()
}""",
        ("ascii", "base64", "hex", "hmac", "sha256", "tagcmp"),
        ghosts=("use Rattle.stack_webhook.specs as webhook_spec",),
    ),
    "webpush": Library(
        "Encrypt Web Push notifications, and sign their VAPID tokens",
        "use stack_webpush::{Fresh, Subscription, origin as push_origin, seal as seal_push, vapid as push_field};",
        """/// The request for a notification of at most 512 bytes: an array that starts with the value of the field
/// `Authorization`, the length of that value, and the body. The body is encrypted to the browser, and it is always 615
/// bytes long, whatever the text is. The token in the field is good for 12 hours.
///
/// `endpoint`, `browser_key` and `auth` are what the browser gave you: the URL, `p256dh` and `auth`, the last two decoded
/// from base64url. `now` is in seconds since 1970. `new_secret` and `new_salt` are random bytes that you draw for this
/// message alone and never use again. `signing_secret` is another one, which you keep: it signs these tokens and nothing
/// else, and the browser subscribed with its public key.
///
/// The endpoint comes from a stranger. So only the push services that are named below are taken, and not every browser
/// uses one of them. If you add one, compare the whole origin. Before you write the URL into a request yourself, refuse
/// one with a byte below 33 or above 126. Send a POST over HTTPS with `Content-Encoding: aes128gcm` and a `TTL`, and do
/// not follow redirects. If the result is None, send nothing.
#[total]
pub fn push_request(
    signing_secret: &[u8; 32], endpoint: &[u8], browser_key: &[u8; 65], auth: &[u8; 16], new_secret: &[u8; 32],
    new_salt: &[u8; 16], text: &[u8], now: u64,
) -> Option<([u8; 1589], usize, [u8; 615])>
    ensures readable {
        (field : List ℕ) (size : ℕ) (body secret key : List ℕ) → result ≡ Some (field, size, body)
            → p256sign_spec.public_key secret ≡ Some key → browser_key.now ≡ webpush_spec.point key
            → webpush_spec.opened secret auth.now body ≡ Some text.now
    }
    ensures made {
        (field : List ℕ) (size : ℕ) (body : List ℕ) → result ≡ Some (field, size, body)
            → webpush_spec.sealed new_secret.now new_salt.now browser_key.now auth.now text.now (512 - length text.now)
                ≡ Some body
    }
    ensures signed {
        (field : List ℕ) (size : ℕ) (body : List ℕ) → result ≡ Some (field, size, body)
            → (size ≤ 1589) × webpush_spec.authorization signing_secret.now
                    (webpush_spec.claims_of (webpush_spec.origin_of endpoint.now) (now + 43200)
                        (bytes "mailto:push@shop.example"))
                ≡ Some (take size field)
    }
    ensures known {
        result ≢ None
            → (webpush_spec.origin_of endpoint.now ≡ bytes "https://fcm.googleapis.com")
                ⊎ (webpush_spec.origin_of endpoint.now ≡ bytes "https://updates.push.services.mozilla.com")
                ⊎ (webpush_spec.origin_of endpoint.now ≡ bytes "https://web.push.apple.com")
    }
    ensures refused {
        result ≡ None
            → (512 < length text.now) ⊎ (99999956799 < now) ⊎ (webpush_spec.origin_right endpoint.now ≡ false)
                ⊎ ((webpush_spec.origin_of endpoint.now ≢ bytes "https://fcm.googleapis.com")
                    × (webpush_spec.origin_of endpoint.now ≢ bytes "https://updates.push.services.mozilla.com")
                    × (webpush_spec.origin_of endpoint.now ≢ bytes "https://web.push.apple.com"))
                ⊎ ((why : webpush_types.Refusal) × webpush_spec.BecauseVapid why signing_secret.now endpoint.now
                    (bytes "mailto:push@shop.example") now (now + 43200) 1589)
                ⊎ ((why : webpush_types.Refusal) × webpush_spec.BecauseSeal why new_secret.now browser_key.now
                    (length text.now) (512 - length text.now) 615)
    }
{
    // A time above this is in milliseconds.
    if text.len() > 512 || now > 99999956799 {
        return None;
    }
    let Some(service) = push_origin(endpoint) else { return None; };
    if service != b"https://fcm.googleapis.com" && service != b"https://updates.push.services.mozilla.com"
        && service != b"https://web.push.apple.com" {
        return None;
    }
    let mut field = [0u8; 1589];
    // The address at which the push service can reach you. Put your own here and in the contract.
    let Ok(size) = push_field(signing_secret, endpoint, b"mailto:push@shop.example", now, now + 43200, &mut field)
    else { return None; };
    let browser = Subscription { public_key: browser_key, auth_secret: auth };
    let fresh = Fresh { secret: *new_secret, salt: *new_salt };
    let mut body = [0u8; 615];
    let Ok(all) = seal_push(&browser, fresh, text, 512 - text.len(), &mut body) else { return None; };
    prove! { all ≡ 615 };
    prove! { take all body ≡ body };
    Some((field, size, body))
}""",
        ("aesgcm", "hkdf", "hmac", "json", "jws", "jwt", "p256", "p256ct", "p256dh", "p256sign", "sha256", "shamir"),
        ghosts=("from native.List use take", "from text.TextBytes use bytes",
                "use Rattle.stack_p256sign.specs as p256sign_spec", "use Rattle.stack_webpush.specs as webpush_spec",
                "use Rattle.stack_webpush.types as webpush_types"),
        rules=("from Rattle.core.specs.Lemmas.Auto use with_elements",
               "from Rattle.stack_webpush.specs.Lemmas.Messages use open-seal",
               "from native.List use take_of_length-le"),
    ),
    "weburl": Library(
        "Read http and https URLs strictly, for servers that fetch what a user gives",
        "use stack_weburl::{Host as UrlHost, Scheme as UrlScheme, WebUrl, read as read_url};",
        """/// A URL that a user gave, if a server may try to fetch it: https, port 443, and a name or an address that
/// `address_to_connect` lets through. Some does not mean that it is safe to connect to a name.
///
/// If the host is a name, look it up once. Give every address to `address_to_connect`, also one that stands in the URL, and
/// connect to what comes back. Keep the name: send `authority` as the Host header, and check the certificate against `host`.
/// Use no proxy, because it looks the name up again. Follow no redirect without doing all of this for its URL.
///
/// For an address in the URL, the contract here says only that it is globally reachable. The list of networks is in the contract
/// of `address_to_connect`, so give that address to it too.
#[total]
pub fn url_to_fetch(text: &[u8]) -> Option<WebUrl<'_>>
    ensures allowed {
        (url : weburl_types.WebUrl) → result ≡ Some url
            → weburl_spec.IsUrl url text.now × (url.scheme ≡ weburl_types.Https) × (url.port ≡ 443)
                × ((address : ipaddr_types.Address) → url.host ≡ weburl_types.Address address
                    → ipaddr_spec.global (ipaddr_spec.unmapped address) ≡ true)
    }
    ensures names {
        (url : weburl_types.WebUrl) (name : _) → weburl_spec.IsUrl url text.now → url.scheme ≡ weburl_types.Https
            → url.port ≡ 443 → url.host ≡ weburl_types.Name name → result ≡ Some url
    }
{
    let url = read_url(text)?;
    if url.scheme != UrlScheme::Https || url.port != 443 {
        return None;
    }
    if let UrlHost::Address(address) = url.host {
        address_to_connect(address)?;
    }
    Some(url)
}""",
        ("hex", "ipaddr"),
        ghosts=("use Rattle.stack_ipaddr.specs as ipaddr_spec", "use Rattle.stack_ipaddr.types as ipaddr_types",
                "use Rattle.stack_weburl.specs as weburl_spec", "use Rattle.stack_weburl.types as weburl_types"),
    ),
    "x25519": Library(
        "Agree on a shared secret with X25519",
        "use stack_x25519::x25519_base;",
        """/// The public key to send to the other side, from 32 secret random bytes.
#[total]
pub fn public_key(secret: &[u8; 32]) -> [u8; 32]
    ensures value { result ≡ x25519_spec.X25519 secret.now x25519_spec.basepoint }
{
    x25519_base(secret)
}""",
        ghosts=("use Rattle.stack_x25519.specs as x25519_spec",),
    ),
    "xwing": Library(
        "Agree on a shared secret with X25519 and ML-KEM-768 together",
        "use stack_xwing::{decapsulate as open_xwing, encapsulate as make_xwing, generate_key_pair};",
        """/// X-Wing, in three steps. It follows version 11 of an Internet-Draft, draft-connolly-cfrg-xwing-kem, which may
/// still change. A later version can give other keys and secrets.
/// First, one side makes a public key from `seed` and keeps the seed, which is its secret key. The seed must be
/// fresh random bytes from a generator that is approved for keys. If the answer is None, which is very rare, try
/// again with a new one.
#[total]
pub fn xwing_public_key(seed: &[u8; 32]) -> Option<[u8; 1216]>
    ensures made {
        (public : List ℕ) → result ≡ Some public
            → xwing_spec.GenerateKeyPairDerand 1008 seed.now ≡ some (seed.now, public)
    }
{
    generate_key_pair(seed)
}

/// Then the other side makes a shared secret and sends `ciphertext`. `random` must be fresh for each call, from
/// such a generator, and secret. None means that the public key cannot be used. Nothing here says whose key it is.
#[total]
pub fn xwing_send(public: &[u8; 1216], random: &[u8; 64], ciphertext: &mut [u8; 1120]) -> Option<[u8; 32]>
    ensures shared {
        (secret : List ℕ) → result ≡ Some secret
            → xwing_spec.KeyCheck public.now
                × xwing_spec.EncapsulateDerand 1008 public.now random.now ≡ some (secret, ciphertext.new)
    }
    ensures kept { result ≡ None → ciphertext.new ≡ ciphertext.old }
{
    make_xwing(public, random, ciphertext)
}

/// Last, the first side finds the same secret. A changed ciphertext gives another secret, and nothing here
/// reports it. The two sides notice when the first message under the secret does not open.
#[total]
pub fn xwing_receive(seed: &[u8; 32], ciphertext: &[u8; 1120]) -> Option<[u8; 32]>
    ensures shared {
        (secret : List ℕ) → result ≡ Some secret
            → xwing_spec.Decapsulate 1008 ciphertext.now seed.now ≡ some secret
    }
{
    open_xwing(seed, ciphertext)
}""",
        ("mlkem", "sha3", "x25519"),
        ghosts=("from std.Option use some", "use Rattle.stack_xwing.specs as xwing_spec"),
    ),
}


# The starter for a library on the left also uses the ones on the right, and Rattle code can only name its direct
# dependencies. So a new project selects them all.
COMPANIONS = {"attest": ("enroll",), "botauth": ("httpsig",), "cwt": ("ed25519",), "enroll": ("passkey",),
              "p256dh": ("hkdf", "p256sign"), "p256sign": ("p256",), "webpush": ("p256sign",),
              "weburl": ("ipaddr",)}


def with_companions(libs) -> tuple[str, ...]:
    selected = set()
    pending = list(libs)
    while pending:
        lib = pending.pop()
        if lib not in selected:
            selected.add(lib)
            pending.extend(COMPANIONS.get(lib, ()))
    return tuple(sorted(selected))


def label(lib: str) -> str:
    if lib not in LIBRARIES:
        raise ValueError(f"unknown Core target {lib!r}")
    return f"@rattlestack_core//{lib}:stack_{lib}"


def catalog() -> str:
    lines = [f"Core {CORE_VERSION}"]
    for lib, info in LIBRARIES.items():
        also = f" (uses {', '.join(info.uses)})" if info.uses else ""
        lines.append(f"  {lib:<10} {info.summary}{also}")
    return "\n".join(lines)


def core_override() -> str:
    return f'''bazel_dep(name = "rattlestack_core", version = "{CORE_VERSION}")
archive_override(
    module_name = "rattlestack_core",
    urls = ["{CORE_URL}"],
    sha256 = "{CORE_SHA256}",
    strip_prefix = "rattlestack-core-{CORE_VERSION}",
)
'''


def _module(name: str, core: bool) -> str:
    base = f'module(name = "{name}")\n\nbazel_dep(name = "rattle")\n'
    return base + ("\n" + core_override() if core else "")


def _core_package(libs: tuple[str, ...]) -> dict:
    reachable = set()
    pending = list(libs)
    while pending:
        lib = pending.pop()
        if lib not in reachable:
            reachable.add(lib)
            pending.extend(LIBRARIES[lib].uses)
    return {
        "schema": "rattlestack-core/1", "module": "rattlestack_core", "version": CORE_VERSION,
        "url": CORE_URL, "sha256": CORE_SHA256, "strip_prefix": f"rattlestack-core-{CORE_VERSION}",
        "libraries": {
            lib: {"label": label(lib), "crate": f"stack_{lib}", "uses": list(LIBRARIES[lib].uses)}
            for lib in sorted(reachable)
        },
    }


def _lock_text(name: str, libs: tuple[str, ...], package: dict | None = None) -> str:
    if package is None and libs:
        package = _core_package(libs)
    doc = {"schema": "rattle-lock/1", "project": name, "direct": sorted(libs), "package": package}
    text = json.dumps(doc, sort_keys=True, indent=2) + "\n"
    if len(text) > 1024 * 1024:
        raise ValueError("Generated lock exceeds 1 MiB.")
    return text


def _build(name: str, libs: tuple[str, ...]) -> str:
    return _build_labels(name, tuple(label(lib) for lib in libs))


def _build_labels(name: str, targets: tuple[str, ...]) -> str:
    deps = ""
    if targets:
        labels = "".join(f'        "{target}",\n' for target in targets)
        deps = f"    deps = [\n{labels}    ],\n"
    return f'''load("@rattle//bazel:rules.bzl", "rattle_library")

rattle_library(
    name = "{name}",
    visibility = ["//visibility:public"],
{deps})
'''


def _starter(libs: tuple[str, ...]) -> str:
    if not libs:
        return _SOURCE
    imports = "\n".join(LIBRARIES[lib].imports for lib in libs)
    ghosts = []
    if any(key in libs for key in ("binary", "frames", "queue", "rle", "text")):
        ghosts.append("from native.List use get_or")
    if "text" in libs:
        ghosts.append("from Rattle.core.specs.Text.Bytes use Lacks")
    if "linear" in libs:
        ghosts.append("from Rattle.stack_linear.specs use valid2, zero, component, dot2")
    if "math" in libs:
        ghosts.extend((
            "from RattleIeee.Float use binary32, canonicalize",
            "from RattleIeee.Arithmetic use sqrt",
            "from Rattle.core.specs.Numbers.F64.Plain use reciprocal",
        ))
    elif "linear" in libs:
        ghosts.append("from RattleIeee.Float use canonicalize")
    for lib in libs:
        ghosts.extend(stmt for stmt in LIBRARIES[lib].ghosts if stmt not in ghosts)
    if ghosts:
        imports += "\n\n" + "\n".join(f"ghost {{ {stmt} }};" for stmt in ghosts)
    examples = "\n\n".join(LIBRARIES[lib].example for lib in libs)
    return f"{imports}\n\n{examples}\n"


def _proofs(libs: tuple[str, ...]) -> str:
    rules = []
    for lib in libs:
        rules.extend(rule for rule in LIBRARIES[lib].rules if rule not in rules)
    if not rules:
        return _PROOFS
    header = _PROOFS.split("\n\n")[0]
    names = ", ".join(["auto", *(rule.split(" use ")[1] for rule in rules)])
    imports = "\n".join(["from Rattle.core.specs.Lemmas.Auto use auto", *rules])
    return (f"{header}\n\n{imports}\n\n"
            "-- The automatic tactic, and what the contracts of the starter need besides.\n"
            f"pub ruleset default_tactic = ({names})\n")


def _name(value: str) -> str:
    if not re.fullmatch(r"[a-z](?:[a-z0-9_]*[a-z0-9])?", value):
        raise argparse.ArgumentTypeError(
            "use a single lowercase ASCII name such as packet_2, starting with a letter "
            "and ending with a letter or digit"
        )
    if value in _RESERVED or re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[1-9]", value):
        raise argparse.ArgumentTypeError(f"{value!r} is reserved, choose another name")
    return value


def _build_args(name: str, module: str) -> list[str]:
    return [
        "--ignore_all_rc_files", "build", "--jobs=3",
        f"--override_module=rattle={module}", "--color=no", "--noshow_progress",
        f"//:{name}",
    ]


def _tasks(name: str) -> str:
    task = {
        "label": f"Check Rattle {name}",
        "type": "process",
        "command": "bazel",
        "args": _build_args(name, "${env:RATTLE_HOME}/rattle"),
        "group": {"kind": "build", "isDefault": True},
        "problemMatcher": "$rattle",
    }
    return json.dumps({"version": "2.0.0", "tasks": [task]}, indent=2) + "\n"


def _readme(name: str, command: str, vscode: bool, libs: tuple[str, ...] = ()) -> str:
    editor = ""
    if vscode:
        editor = """
## VS Code

Install [Rattle and AnTT](https://github.com/rattle-stack/tools/tree/main/vscode)
for the `$rattle` problem matcher. Open this directory with `RATTLE_HOME` set
in VS Code's environment and run **Tasks: Run Build Task**. Check **Problems**
for source locations and the terminal for proof details.
"""
    description = """The `identity` function in [src/lib.rt](src/lib.rt) promises to return
its input for every `u16` value. The `preserved` clause states that promise."""
    lemmas = " and the lemmas that these contracts need" if any(LIBRARIES[lib].rules for lib in libs) else ""
    example = """To see a failed proof, change only the body of `identity` to `0` and rebuild.
Look for `returns-clause-preserved` in the output. Restore `value` and
run the build again. A successful build should exit with status 0."""
    if libs:
        lines = [
            f"- [stack_{lib}](https://github.com/rattle-stack/core/tree/v{CORE_VERSION}/{lib}) — {LIBRARIES[lib].summary}"
            for lib in libs
        ]
        description = (
            "The [starter](src/lib.rt) uses these RattleStack Core targets.\n\n"
            + "\n".join(lines)
            + f"\n\nThe root MODULE.bazel pins Core to `{CORE_VERSION}` "
            "and checks the downloaded archive digest."
        )
        example = ("Inspect the public functions with `rattle-contracts list --whole-file --public src/lib.rt`. "
                   "This optional reader shows the written contracts. Use the build for proof checking.")
    return f"""# {name}

{description}

[proofs/Lib.antt](proofs/Lib.antt) selects the automatic AnTT tactic{lemmas}.

## Check the library

Commit `rattle.lock` with this project. After a successful build, commit
`MODULE.bazel.lock` too. Run `rattle-lock --check` for a local dependency
check or `rattle-check --locked` to enforce both files during the build.

Use x86-64 Linux with AVX2, GCC, Bazel 9.3.1 and a built Rattle toolchain.
Set `RATTLE_HOME` to the absolute directory containing `rattle/MODULE.bazel`
and `rattle/build/rattle`. Run this command from the project root.

```sh
{command}
```

{example}
{editor}
## Attribution

The proof template and build layout follow the [Rattle guide]({_GUIDE}).
Rattle, copyright 2026 Anthropic PBC. This product includes software developed
at Anthropic PBC. See the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
"""


_SKILL = "https://github.com/anthropics/rattle/blob/main/skills/rattle/SKILL.md"
_DIRECTORY = "https://rattle-stack.github.io/registry/llms.txt"


def _agents(name: str) -> str:
    """Short standing instructions for a coding agent. Every line costs the reader context."""
    return f"""# Working in this Rattle project

Rattle is not Rust, and its proofs are written in AnTT. Before you write a
`.rt` or `.antt` file, read `$RATTLE_HOME/skills/rattle/SKILL.md` from the
Rattle checkout, or [the same skill online]({_SKILL}).

## Look for a library before you write one

A byte reader, parser or numeric helper with contracts and proofs may already
be published. Search first. Writing and proving your own comes second.

```sh
rattle-stack search WORD
rattle-stack show ID
rattle-stack add ID@VERSION
```

`search` takes a word such as `packet` or `queue`. `show` gives the author,
exact version, release digest and what was checked. `add` only previews the
change to `BUILD.bazel` and `rattle.lock`, then prints example imports for
`src/lib.rt`. Show that preview to the project owner, and repeat the command
with `--apply` once they agree. The whole directory is one page of plain text
at {_DIRECTORY}.

If `rattle-stack` is missing, run `python3 -m pip install "rattle-init=={__version__}"`
in a Python 3.11+ virtual environment.

## Check your work

- `rattle-stack lock --check` confirms that `rattle.lock` matches the build
  files. Run it after any dependency change.
- `rattle-check --locked` builds `//:{name}` and checks its proofs. It needs
  x86-64 Linux, the Rattle toolchain and `RATTLE_HOME`. Report the exit status.
  Output without diagnostics does not show that a proof passed.
- `rattle-stack check --dry-run` prints the build command and runs nothing, so
  it is no evidence either way.

Change dependencies with `rattle-stack add`, `upgrade` and `remove`. Leave
`rattle.lock`, `MODULE.bazel.lock` and anything under `vendor/` to those commands.
"""


def _files(name: str, command: str, vscode: bool, libs: tuple[str, ...] = ()) -> dict[str, str]:
    files = {
        "MODULE.bazel": _module(name, bool(libs)),
        "BUILD.bazel": _build(name, libs),
        "rattle.lock": _lock_text(name, libs),
        "src/lib.rt": _starter(libs),
        "proofs/Lib.antt": _proofs(libs),
        ".gitignore": "/bazel-*\n",
        "README.md": _readme(name, command, vscode, libs),
        "AGENTS.md": _agents(name),
        # Claude Code reads CLAUDE.md. This one line imports the shared file.
        "CLAUDE.md": "@AGENTS.md\n",
    }
    if vscode:
        files[".vscode/tasks.json"] = _tasks(name)
    return files


def _external_files(name, command, vscode, spec, path, libraries):
    """Create a fresh project only. No expressions or source come from the catalog."""
    plan = spec.select(path, libraries, vendor=True)
    if name == spec.module or any(name == spec.libraries[k].crate for k in plan.closure):
        raise ValueError(f"Project name {name!r} conflicts with a selected module or crate.")
    files = _files(name, command, vscode)
    files["MODULE.bazel"] += "\n" + plan.module_bazel
    files["BUILD.bazel"] = _build_labels(name, plan.deps)
    files["rattle.lock"] = _lock_text(name, libraries, spec.snapshot(libraries, plan.sources))
    if plan.sources is not None:
        files[".gitattributes"] = "vendor/** -text\n"
        files.update({f"{spec.vendor_path}/{key}": body for key, body in plan.sources.items()})
    lines = [
        f"## Using {spec.module} {spec.version}",
        "",
        "The generated identity example exercises the build. The selected libraries are",
        "available for your own functions. Review the package and its build rules first.",
        "",
        *(f"- `{label}`" for label in plan.deps),
    ]
    if plan.imports:
        lines.extend(["", "Example imports for `src/lib.rt`", "", "```rust", *plan.imports, "```"])
    if plan.qualified:
        lines.extend(["", "Call these symbols by their qualified names to avoid collisions."])
        lines.extend(f"- `{name}`" for name in plan.qualified)
    if spec.local:
        lines.extend(["", f"Commit the verified sources under `{spec.vendor_path}/` with `rattle.lock`.",
                      "Use `rattle-lock --check` to detect changed, missing or extra files."])
    files["README.md"] += "\n" + "\n".join(lines) + "\n"
    return files


def _write(root: Path, files: dict[str, str | bytes]) -> None:
    # Create every parent exactly once. Nothing inside the new root may already exist.
    parents = {p for name in files for p in Path(name).parents if p != Path(".")}
    for parent in sorted(parents):
        (root / parent).mkdir()
    for path, contents in files.items():
        with (root / path).open("xb") as stream:
            stream.write(contents if isinstance(contents, bytes) else contents.encode("utf-8"))


def _server_launch(argv: list[str]) -> bool:
    """True for `rattle-init mcp --root DIR ...`. The generator has no --root option."""
    return argv[:1] == ["mcp"] and any(a == "--root" or a.startswith("--root=") for a in argv[1:])


def main(argv: list[str] | None = None) -> int:
    if argv is None and _server_launch(sys.argv[1:]):
        # An MCP client that starts this package by its own name, such as
        # `uvx --with "rattle-init[mcp]" rattle-init mcp --root DIR`, lands here.
        import rattle_stack
        return rattle_stack.main(sys.argv[1:])
    parser = argparse.ArgumentParser(
        prog="rattle-init", allow_abbrev=False,
        description="Create a new Bazel Rattle library in the current directory.",
    )
    version_flag(parser)
    parser.add_argument("name", nargs="?", type=_name, help="library and folder name, e.g. packet_2")
    parser.add_argument("--dry-run", action="store_true", help="preview files without writing")
    parser.add_argument("--vscode", action="store_true", help="include a $rattle build task")
    parser.add_argument("--with", action="append", dest="libraries", metavar="LIBRARY",
                        default=[], help="select a target. Repeat for multiple targets")
    parser.add_argument("--catalog", type=Path, action="append", metavar="FILE",
                        help="select from an external catalog instead of Core")
    parser.add_argument("--list", action="store_true", help="show available targets")
    args = parser.parse_args(argv)
    spec = None
    if args.catalog:
        if len(args.catalog) != 1:
            parser.error("provide only one --catalog FILE")
        if not args.list and not args.libraries:
            parser.error("use --with LIBRARY to select a target from the catalog")
        # Keep the standalone, Core-only generator usable without the package.
        from rattle_catalog import parse_catalog, read_json
        try:
            spec = parse_catalog(read_json(args.catalog[0]))
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if args.list:
        if args.name or args.vscode or args.libraries or args.dry_run:
            parser.error("use --list on its own")
        print(spec.listing() if spec else catalog())
        return 0
    if args.name is None:
        parser.error("provide a new library name")
    libraries = tuple(sorted(set(args.libraries)))
    root = Path(args.name)
    command = " ".join(["bazel", *_build_args(args.name, '"$RATTLE_HOME/rattle"')])
    if spec:
        try:
            files = _external_files(args.name, command, args.vscode, spec, args.catalog[0], libraries)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    else:
        unknown = sorted(set(libraries) - set(LIBRARIES))
        if unknown:
            parser.error(f"unknown Core libraries {', '.join(unknown)}. Use --list.")
        libraries = with_companions(libraries)
        if any(args.name == f"stack_{lib}" for lib in libraries):
            parser.error("Project name conflicts with a selected Core crate.")
        files = _files(args.name, command, args.vscode, libraries)

    try:
        if args.dry_run:
            # A dangling symlink also occupies the destination.
            try:
                root.lstat()
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError
        else:
            root.mkdir()
    except FileExistsError:
        print(f"rattle-init: {root} already exists. Choose a new name.", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"rattle-init: {error}", file=sys.stderr)
        return 2

    if libraries:
        title = f"{spec.module} {spec.version}" if spec else f"Core {CORE_VERSION}"
        print(f"{title} - direct targets: {', '.join(libraries)}")
    if args.dry_run:
        print(f"Would create //:{args.name}")
        for path in files:
            print(f"  {root / path}")
        return 0

    try:
        _write(root, files)
    except OSError as error:
        print(f"rattle-init: {error}. Incomplete project left in {root}/.", file=sys.stderr)
        return 2

    print(f"Created {root}/ with target //:{args.name}.")
    print("On Linux with RATTLE_HOME set, use rattle-check in your new project or run")
    print(f"  cd ./{root}\n  {command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
