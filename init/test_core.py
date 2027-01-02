"""Public consumer workflow and safe edits to generated Bazel projects."""
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rattle_add as add
import rattle_check as check
import rattle_init as init


# An independent inventory. Do not derive expected edges from the generator.
EXPECTED_USES = {
    "aead": ["chacha20", "poly1305", "tagcmp"],
    "aesgcm": ["shamir", "tagcmp"],
    "age": ["aead", "base64", "hkdf", "hmac", "x25519"],
    "agepass": ["aead", "age", "base64", "chacha20", "hkdf", "hmac", "poly1305", "scrypt", "sha256"], "argon2": ["blake2b"],
    "ascii": [],
    "attest": ["cbor", "ed25519", "enroll", "json", "jws", "jwt", "p256", "passkey", "sha256"],
    "base32": [], "base64": [], "binary": ["bytes"],
    "bits": [], "blake2b": [], "blake2s": [],
    "botauth": ["ed25519", "httpsig", "json", "jwk", "jws", "jwt", "sha256"], "bytes": [], "calendar": [], "cbor": [], "chacha20": [],
    "checkpoint": ["base64", "ed25519", "hex", "merkle", "sha256"], "checksum": [],
    "codeflow": ["ipaddr", "jws", "sha256", "tagcmp", "weburl"],
    "cose": ["cbor", "ed25519", "p256", "p256ct", "p256sign", "sha256"], "crc": [],
    "cwt": ["cbor", "cose", "ed25519", "p256sign"], "digest": ["base64", "sha256", "sha512"],
    "dpop": ["ed25519", "ipaddr", "json", "jwk", "jws", "jwt", "sha256", "weburl"],
    "ed25519": ["sha512"], "enroll": ["ed25519", "json", "jws", "jwt", "p256", "passkey", "sha256"],
    "frames": ["binary"], "hex": [], "hkdf": ["hmac", "sha256"],
    "hkdf512": ["hmac512", "sha512"], "hmac": ["sha256", "tagcmp"], "hmac512": ["sha512", "tagcmp"],
    "hpke": ["aead", "chacha20", "hkdf", "hmac", "poly1305", "sha256", "x25519"],
    "hpkep256": ["aead", "aesgcm", "chacha20", "hkdf", "hmac", "hpke", "p256", "p256ct", "p256dh", "p256sign", "poly1305",
                 "sha256", "shamir"],
    "httpsig": ["base64", "ed25519"], "inverse": ["numbers"], "ipaddr": ["hex"], "json": [], "jwk": ["json", "jws", "jwt", "p256", "sha256"],
    "jws": ["ed25519", "hmac", "p256", "p256ct", "p256sign", "sha256"], "jwt": ["hmac", "json", "jws"],
    "linear": ["math"], "localgate": [], "math": [], "matrix": ["linear"],
    "mcpmeta": ["hex", "json", "weburl"],
    "merkle": ["sha256", "tagcmp"], "minisig": ["base64", "blake2b", "ed25519", "scrypt", "tagcmp"],
    "mldsa": ["sha3"],
    "mlkem": ["sha3", "tagcmp"], "numbers": [], "otp": ["hmac", "sha256"],
    "p256": ["numbers", "sha256"], "p256ct": ["p256"], "p256dh": ["p256", "p256ct", "p256sign"],
    "p256sign": ["hmac", "p256", "p256ct", "sha256"], "paseto": ["blake2b", "chacha20", "ed25519", "jws", "tagcmp"],
    "passkey": ["ed25519", "json", "jws", "jwt", "p256", "sha256"],
    "phc": ["argon2", "blake2b", "tagcmp"], "poly1305": [], "queue": [], "rle": [], "scrypt": ["hmac", "sha256"], "sha256": [], "sha3": [], "sha512": [], "shamir": [], "siphash": [], "slip": [], "spans": [],
    "sshsig": ["base64", "ed25519", "sha256", "sha512"],
    "tagcmp": [], "text": [], "varint": [],
    "webhook": ["ascii", "base64", "hex", "hmac", "sha256", "tagcmp"],
    "webpush": ["aesgcm", "hkdf", "hmac", "json", "jws", "jwt", "p256", "p256ct", "p256dh", "p256sign", "sha256", "shamir"],
    "weburl": ["hex", "ipaddr"], "x25519": [], "xwing": ["mlkem", "sha3", "x25519"],
}


def expected_closure(names):
    reachable = set(names)
    while True:
        extended = reachable | {child for key in reachable for child in EXPECTED_USES[key]}
        if extended == reachable:
            return sorted(reachable)
        reachable = extended


def paired(names):
    """What a new project selects. The starter for enroll also names a type of passkey, and botauth one of httpsig. That
    for attest names types of enroll and passkey, and that for cwt the public key of ed25519. Those for p256dh and
    webpush call or name p256sign, whose starter calls p256, and p256dh calls hkdf. That for weburl calls the
    starter for ipaddr."""
    signs = not {"p256dh", "p256sign", "webpush"}.isdisjoint(names)
    return tuple(key for key in EXPECTED_USES if key in names or key == "enroll" and "attest" in names
                 or key == "passkey" and not {"attest", "enroll"}.isdisjoint(names)
                 or key == "ed25519" and "cwt" in names
                 or key == "httpsig" and "botauth" in names or key == "hkdf" and "p256dh" in names
                 or key == "ipaddr" and "weburl" in names
                 or key in ("p256", "p256sign") and signs)


def all_selections():
    """Every choice of up to three targets, and every choice that leaves out at most two."""
    count = len(EXPECTED_USES)
    for size in (0, 1, 2, 3, count - 2, count - 1, count):
        yield from map(paired, itertools.combinations(EXPECTED_USES, size))


def cli_selections():
    """Write a few selections to disk. Opt into writing all of them locally."""
    if os.environ.get("RATTLE_TEST_ALL_STARTERS") == "1":
        yield from all_selections()
        return
    yield ()
    for key in EXPECTED_USES:
        yield paired((key,))
    yield ("binary", "frames")
    yield ("linear", "matrix")
    yield ("frames", "matrix")
    yield ("ascii", "binary", "bytes", "linear", "math", "spans")
    yield ("frames", "matrix", "queue", "rle", "text")
    yield tuple(EXPECTED_USES)


class DocsTests(unittest.TestCase):
    def test_readme_lists_every_library_at_the_pinned_version(self):
        text = (Path(__file__).resolve().parent / "README.md").read_text(encoding="utf-8")
        for key, library in init.LIBRARIES.items():
            uses = [name for name in expected_closure([key]) if name != key]
            row = (f"| [{key}](https://github.com/rattle-stack/core/tree/v{init.CORE_VERSION}/{key}) | "
                   f"{library.summary} | {', '.join(uses) or '—'} |")
            self.assertIn(row, text)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="rattle-core-workflow-")))
        self.enterContext(contextlib.chdir(self.folder))

    def invoke(self, fn, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = fn(list(args))
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expect, err.getvalue())
        if not expect:
            self.assertEqual(err.getvalue(), "")
        return (err if expect else out).getvalue()

    def test_generated_projects_and_cli_previews(self):
        for number, libs in enumerate(cli_selections()):
            if not libs:
                continue
            with self.subTest(libs=libs):
                flags = [arg for lib in reversed(libs) for arg in ("--with", lib)]
                app = f"app_{number}"
                self.invoke(init.main, app, "--vscode", *flags)
                with contextlib.chdir(app):
                    source = Path("src/lib.rt").read_text()
                    module = Path("MODULE.bazel").read_text()
                    build = Path("BUILD.bazel").read_text()
                    self.assertEqual(module.count("archive_override("), 1)
                    self.assertEqual(module.count(init.CORE_SHA256), 1)
                    self.assertIn(init.CORE_URL, module)
                    self.assertIn(init.CORE_VERSION, module)
                    for key, spec in init.LIBRARIES.items():
                        expected = int(key in libs)
                        self.assertEqual(source.count(spec.imports), expected)
                        self.assertEqual(build.count(init.label(key)), expected)
                        self.assertEqual(source.count(spec.example), expected)
                    self.assertNotIn("fn identity(", source)
                    self.assertEqual(add.inspect(Path("."))[:2], (app, libs))
                    preview = json.loads(self.invoke(check.main, "--json", "--dry-run"))
                    self.assertEqual(preview["status"], "dry_run")
                    self.assertEqual(preview["target"], "//:" + app)

    def test_enroll_brings_passkey_to_a_new_project_only(self):
        self.assertIn("direct targets: enroll, passkey", self.invoke(init.main, "site", "--with", "enroll"))
        self.assertEqual(add.inspect(Path("site"))[1], ("enroll", "passkey"))
        source = Path("site/src/lib.rt").read_text(encoding="utf-8")
        self.assertIn("Policy as PasskeyPolicy", source)
        self.assertIn("PasskeyPolicy::new(rp_id, origin)", init.LIBRARIES["enroll"].example)
        self.invoke(init.main, "logins", "--with", "passkey")
        self.assertEqual(add.inspect(Path("logins"))[1], ("passkey",))
        self.invoke(init.main, "later")
        self.invoke(add.main, "--project", "later", "enroll")
        self.assertEqual(add.inspect(Path("later"))[1], ("enroll",))

    def test_botauth_brings_httpsig_to_a_new_project_only(self):
        self.assertIn("direct targets: botauth, httpsig", self.invoke(init.main, "site", "--with", "botauth"))
        self.assertEqual(add.inspect(Path("site"))[1], ("botauth", "httpsig"))
        self.assertIn("use stack_httpsig::{Component,", Path("site/src/lib.rt").read_text(encoding="utf-8"))
        self.assertIn("Component { identifier:", init.LIBRARIES["botauth"].example)
        self.invoke(init.main, "later")
        self.invoke(add.main, "--project", "later", "botauth")
        self.assertEqual(add.inspect(Path("later"))[1], ("botauth",))

    def test_attest_and_cwt_bring_what_they_name(self):
        for key, direct in (("attest", ("attest", "enroll", "passkey")), ("cwt", ("cwt", "ed25519"))):
            self.invoke(init.main, f"site_{key}", "--with", key)
            self.assertEqual(add.inspect(Path(f"site_{key}"))[1], direct)
            self.invoke(init.main, f"later_{key}")
            self.invoke(add.main, "--project", f"later_{key}", key)
            self.assertEqual(add.inspect(Path(f"later_{key}"))[1], (key,))

    def test_weburl_brings_ipaddr_to_a_new_project_only(self):
        self.invoke(init.main, "fetcher", "--with", "weburl")
        self.assertEqual(add.inspect(Path("fetcher"))[1], ("ipaddr", "weburl"))
        source = Path("fetcher/src/lib.rt").read_text(encoding="utf-8")
        self.assertEqual(source.count("pub fn address_to_connect("), 1)
        self.assertEqual(source.count("ghost { use Rattle.stack_ipaddr.specs as ipaddr_spec };"), 1)
        self.invoke(init.main, "later")
        self.invoke(add.main, "--project", "later", "weburl")
        self.assertEqual(add.inspect(Path("later"))[1], ("weburl",))

    def test_codeflow_and_localgate_bring_nothing(self):
        # The starters name only their own library, so what codeflow builds on stays out of the direct targets.
        for key in ("codeflow", "localgate"):
            self.invoke(init.main, f"site_{key}", "--with", key)
            self.assertEqual(add.inspect(Path(f"site_{key}"))[1], (key,))
        gate = Path("site_localgate/src/lib.rt").read_text(encoding="utf-8")
        self.assertEqual(gate.count("pub fn local_status"), 2)
        self.assertEqual(Path("site_localgate/proofs/Lib.antt").read_text(encoding="utf-8"), init._PROOFS)
        self.assertIn("pub ruleset default_tactic = (auto, with_elements)\n",
                      Path("site_codeflow/proofs/Lib.antt").read_text(encoding="utf-8"))

    def test_dpop_and_mcpmeta_bring_nothing(self):
        for key in ("dpop", "mcpmeta"):
            self.invoke(init.main, f"site_{key}", "--with", key)
            self.assertEqual(add.inspect(Path(f"site_{key}"))[1], (key,))
            self.assertIn("pub ruleset default_tactic = (auto, with_elements)\n",
                          Path(f"site_{key}/proofs/Lib.antt").read_text(encoding="utf-8"))
        api = Path("site_dpop/src/lib.rt").read_text(encoding="utf-8")
        client = Path("site_mcpmeta/src/lib.rt").read_text(encoding="utf-8")
        # What stays with the user has to be said where they read it.
        for source, words in ((api, ("comes from your configuration", "through the whole second", "one atomic step")),
                              (client, ("by issuer and resource together", "follow no redirect", "Store with `state`"))):
            for text in words:
                self.assertIn(text, source)

    def test_p256_starters_bring_what_they_call(self):
        for key, direct in (("p256ct", ("p256ct",)), ("p256sign", ("p256", "p256sign")),
                            ("p256dh", ("hkdf", "p256", "p256dh", "p256sign")),
                            ("webpush", ("p256", "p256sign", "webpush")), ("hpkep256", ("hpkep256",))):
            self.invoke(init.main, f"site_{key}", "--with", key)
            self.assertEqual(add.inspect(Path(f"site_{key}"))[1], direct)
        self.invoke(init.main, "later")
        self.invoke(add.main, "--project", "later", "p256dh")
        self.assertEqual(add.inspect(Path("later"))[1], ("p256dh",))

    def test_lemmas_join_the_automatic_tactic(self):
        self.invoke(init.main, "plain", "--with", "p256")
        self.assertEqual(Path("plain/proofs/Lib.antt").read_text(encoding="utf-8"), init._PROOFS)
        self.assertIn("selects the automatic AnTT tactic.", Path("plain/README.md").read_text(encoding="utf-8"))
        self.invoke(init.main, "push", "--with", "webpush", "--with", "p256dh")
        proofs = Path("push/proofs/Lib.antt").read_text(encoding="utf-8")
        self.assertTrue(proofs.startswith(init._PROOFS.split("\n\n")[0] + "\n\n"))
        # Two starters need this one, and it is imported once.
        self.assertEqual(proofs.count("from Rattle.core.specs.Lemmas.Auto use with_elements\n"), 1)
        self.assertTrue(proofs.endswith(
            "pub ruleset default_tactic = (auto, with_elements, same-secret, accepted, open-seal, take_of_length-le)\n"))
        self.assertIn("tactic and the lemmas that these contracts need.", Path("push/README.md").read_text(encoding="utf-8"))

    def test_static_metadata(self):
        self.assertIn("binary", self.invoke(init.main, "--list"))
        listing = json.loads(self.invoke(add.main, "--list", "--json"))
        self.assertEqual(listing["module"], "rattlestack_core")
        self.assertRegex(listing["sha256"], "^[0-9a-f]{64}$")
        direct = {x["library"]: x["uses"] for x in listing["targets"]}
        self.assertEqual(direct, EXPECTED_USES)
        snippet = self.invoke(add.main, "--print", "binary", "binary")
        self.assertEqual(snippet.count("archive_override("), 1)
        self.assertEqual(snippet.count(init.label("binary")), 1)
        self.assertNotIn(init.label("bytes"), snippet)
        self.assertFalse(list(self.folder.iterdir()))

    def test_add_preserves_source_and_handles_repeats(self):
        self.invoke(init.main, "consumer")
        with contextlib.chdir("consumer"):
            contents = Path("src/lib.rt").read_bytes() + b"// A user's work.\n"
            Path("src/lib.rt").write_bytes(contents)
            before = add.inspect(Path("."))
            self.assertFalse(json.loads(self.invoke(add.main,"--check","--json"))["configured"])
            diff = self.invoke(add.main, "--dry-run", "binary")
            self.assertIn(init.CORE_SHA256,diff)
            self.assertIn(init.label("binary"),diff)
            self.assertEqual(before, add.inspect(Path(".")))
            self.invoke(add.main, "binary")
            self.invoke(add.main, "math", "binary", "math")
            self.assertEqual(Path("src/lib.rt").read_bytes(), contents)
            current = add.inspect(Path("."))
            self.assertEqual(current[1], ("binary", "math"))
            self.assertIn("already", self.invoke(add.main, "math"))
            self.assertEqual(current, add.inspect(Path(".")))
            self.assertEqual(Path("MODULE.bazel").read_text().count("archive_override("), 1)

    def test_unknown_dependency_and_module_collisions(self):
        for args in (("app","--with","invalid"), ("stack_binary",), ("stack_linear",),
                     ("rattlestack_core",), ("--list","app"), ("--with","spans")):
            self.invoke(init.main,*args,expect=2)
        for args in ((), ("not_a_package",), ("--check","bytes"), ("--json","bytes")):
            self.invoke(add.main,*args,expect=2)
        self.assertFalse(list(self.folder.iterdir()))

    def test_pin_and_build_drift_are_never_overwritten(self):
        for i, key in enumerate(("MODULE.bazel","BUILD.bazel")):
            self.invoke(init.main, "app"+str(i), "--with", "bytes")
            with contextlib.chdir("app"+str(i)):
                path = Path(key)
                edited = path.read_text().replace(init.CORE_SHA256,"0"*64) + "# custom\n"
                path.write_text(edited)
                for args in (("--check",), ("linear",), ("--dry-run","binary")):
                    self.invoke(add.main, *args, expect=2)
                self.assertEqual(path.read_text(), edited)

    def test_invalid_configuration_is_machine_readable(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(add.main(["--check", "--json"]), 2)
        self.assertIn("MODULE.bazel", json.loads(output.getvalue())["error"])

    def test_linked_files_are_refused(self):
        self.invoke(init.main, "base")
        Path("linked").mkdir()
        for name in ("BUILD.bazel","MODULE.bazel"):
            (Path("linked") / name).symlink_to(Path("../base") / name)
        self.invoke(add.main, "--project","linked","bytes",expect=2)
        self.assertEqual(add.inspect(Path("base"))[1], ())

    def test_read_only_build_refuses_both_updates(self):
        self.invoke(init.main, "consumer")
        with contextlib.chdir("consumer"):
            before = add.inspect(Path("."))
            build = Path("BUILD.bazel")
            mode = build.stat().st_mode
            try:
                build.chmod(0o444)
                self.assertIn("read-only", self.invoke(add.main, "binary", expect=2))
                self.assertIn(init.label("binary"), self.invoke(add.main, "--dry-run", "binary"))
                self.assertEqual(before, add.inspect(Path(".")))
            finally:
                build.chmod(mode)

    def test_crlf_preserved_per_file(self):
        self.invoke(init.main, "wire")
        with contextlib.chdir("wire"):
            build = Path("BUILD.bazel")
            build.write_bytes(build.read_bytes().replace(b"\n", b"\r\n"))
            self.invoke(add.main, "binary")
            self.invoke(add.main, "bytes")
            self.assertIn(b"\r\n", build.read_bytes())
            self.assertNotIn(b"\n", build.read_bytes().replace(b"\r\n", b""))
            self.assertNotIn(b"\r", Path("MODULE.bazel").read_bytes())
            self.assertEqual(add.inspect(Path("."))[1], ("binary", "bytes"))
            build.write_bytes(build.read_bytes().replace(b"\r\n", b"\n", 1))
            self.assertIn("line endings", self.invoke(add.main, "linear", expect=2))

    def test_ascii_console_never_leaves_empty_project(self):
        output = io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)
        with contextlib.redirect_stdout(output):
            self.assertEqual(init.main(["wire", "--with", "binary"]), 0)
            self.assertEqual(add.main(["--project", "wire", "linear"]), 0)
        self.assertTrue(Path("wire/src/lib.rt").is_file())

    def test_partial_update_recovers_without_losing_user_files(self):
        self.invoke(init.main, "app")
        calls = []
        def interrupt(path,before,after):
            calls.append(path.name)
            if path.name == "BUILD.bazel":
                raise OSError("interrupted")
            real_update(path,before,after)
        real_update = add._update
        with patch.object(add,"_update",side_effect=interrupt):
            self.invoke(add.main, "--project","app","spans",expect=2)
        self.assertEqual(calls, ["MODULE.bazel","BUILD.bazel"])
        self.assertEqual(add.inspect(Path("app"))[1], ())
        state = json.loads(self.invoke(add.main, "--project", "app", "--check", "--json"))
        self.assertFalse(state["configured"])
        self.assertEqual(state["pin"]["targets"], [])
        self.assertEqual(state["pin"]["sha256"], init.CORE_SHA256)
        self.invoke(add.main, "--project","app","spans")
        self.assertEqual(add.inspect(Path("app"))[1], ("spans",))


if __name__ == "__main__":
    unittest.main()
