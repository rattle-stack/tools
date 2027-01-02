"""Offline tests, including the actual command-line exit statuses."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

from rattle_contracts import (
    ContractError,
    Parameter,
    compare,
    compare_declarations,
    outline,
    parse,
)

HERE = Path(__file__).resolve().parent
BEFORE = "examples/before.rt"
AFTER = "examples/after.rt"
PROVIDER = "examples/provider.txt"
MATH = """//! A self-contained fixture for floating-point declarations.
#![total]
use core::num::MaybeNan;
ghost { from Example.Float use single, double };
ghost {
    from Example.Numbers.Round use canonical // } ignored
};
#[total]
pub fn normalize(x: f32) -> f32
    ensures rounded { canonical single result ≡ canonical single x }
{ x }
fn pass(x: MaybeNan < /* precision */ f64 >) -> MaybeNan<f64> { x }
"""


def run(*args, data=b""):
    return subprocess.run(
        [sys.executable, "-B", "rattle_contracts.py", *args],
        cwd=HERE,
        input=data,
        capture_output=True,
    )


class ParseTests(unittest.TestCase):
    def test_file_context_and_floating_types_round_trip(self):
        public, private = parse(MATH)
        self.assertEqual(public.signature.attributes, ("total",))
        self.assertEqual(private.signature.attributes, ())
        self.assertEqual(private.signature.parameters, (Parameter("x", "MaybeNan<f64>"),))
        self.assertEqual(private.signature.return_type, "MaybeNan<f64>")
        self.assertEqual(public.span.start.line, 8)
        for fn in (public, private):
            self.assertEqual(fn.crate_attributes[0].name, "total")
            self.assertEqual(fn.ghost_imports[0].names, ("single", "double"))
            self.assertEqual(fn.ghost_imports[1].module, "Example.Numbers.Round")
            self.assertEqual(fn.ghost_imports[1].names, ("canonical",))
            for item in (*fn.crate_attributes, *fn.ghost_imports, fn):
                original = MATH[item.span.start.offset : item.span.end.offset]
                self.assertEqual(item.text, original)
            self.assertNotIn("ghost", fn.text)
            (stub,) = parse(fn.as_stub())
            self.assertTrue(stub.stub)
            self.assertEqual(stub, fn)

    def test_nested_tuple_and_qualified_maybe_nan(self):
        source = "fn pair(x: (MaybeNan<f32>, f64)) -> (core::num::MaybeNan<f64>, u8);"
        (fn,) = parse(source)
        self.assertEqual(fn.signature.parameters[0].type, "(MaybeNan<f32>, f64)")
        self.assertEqual(fn.signature.return_type, "(core::num::MaybeNan<f64>, u8)")

    def test_rejects_unrecognized_or_ambiguous_directives(self):
        for prefix in (
            "ghost { fn hidden() {} };",
            "ghost { from A use a; fn hidden() {} };",
            "ghost { from A use a }",
            "ghost { from A use a };;",
            "ghost { from A.B use };",
            "ghost { from A. use a };",
            "ghost { from A::B use a };",
            "ghost { from A use * };",
            "ghost { from A use a, };",
            "ghost { from A use a as alias };",
            "ghost { from A use a, a };",
            "ghost { from A use a }; ghost { from B use a };",
            "fn prior() {} ghost { from A use a };",
            "#![total] #![total]",
            "use ordinary::value; #![total]",
            "fn prior() {} #![total]",
            "#![partial]",
            "#![total(extra)]",
        ):
            with self.subTest(prefix=prefix):
                with self.assertRaisesRegex(ContractError, r"^math\.rt:1:\d+: "):
                    parse(prefix + " pub fn ok() {}", "math.rt")

    def test_rejects_other_generics_and_invalid_float_arguments(self):
        for name in (
            "MaybeNan",
            "MaybeNan<>",
            "MaybeNan<u32>",
            "MaybeNan<T>",
            "MaybeNan<f32, f64>",
            "MaybeNan<f64",
            "MaybeNan<MaybeNan<f32>>",
            "Other<f32>",
            "other::MaybeNan<f32>",
            "MaybeNan<f32>::Inner",
        ):
            with self.subTest(name=name):
                with self.assertRaises(ContractError):
                    parse(f"fn f(x: {name}) {{}}")
                with self.assertRaises(ContractError):
                    parse(f"fn f() -> {name};")

    def test_grouped_imports_attributes_and_tuple_types(self):
        source = """
            use bytes::{read, write,};
            use another::module::name;
            #[total]
            pub fn split(value: (u8, (u16, u32)), extra: item::Word,)
              -> (u8, u16,)
              requires valid { value.0 ≤ 32 }
              ensures valid { result.0 ≡ value.0 }
            { if value.0 > 0 { (1, 2) } else { (0, 3) } }
            fn private() {}
        """
        first, second = parse(source)
        self.assertEqual(first.name, "split")
        self.assertTrue(first.signature.public)
        self.assertEqual(first.signature.attributes, ("total",))
        self.assertEqual(
            first.signature.parameters,
            (
                Parameter("value", "(u8, (u16, u32))"),
                Parameter("extra", "item::Word"),
            ),
        )
        self.assertEqual(first.signature.return_type, "(u8, u16)")
        self.assertFalse(first.stub)
        self.assertEqual([c.label for c in first.clauses], ["valid", "valid"])
        self.assertFalse(second.signature.public)
        self.assertIsNone(second.signature.return_type)
        self.assertEqual(second.clauses, ())

    def test_multiline_unicode_crlf_spans_round_trip(self):
        source = (
            "// π 🪶\r\n  #[total]\r\npub fn f(\r\n x: u8\r\n) -> u8\r\n"
            "\trequires { x ≤ 15 }\r\n  ensures same {\r\n"
            "     result ≡ x // comment\r\n  };"
        )
        (fn,) = parse(source)
        self.assertTrue(fn.stub)
        self.assertEqual((fn.span.start.line, fn.span.start.column), (2, 3))
        self.assertEqual((fn.span.end.line, fn.span.end.column), (9, 4))
        self.assertEqual(fn.signature.span.end.line, 5)
        self.assertEqual(fn.clauses[0].span.start.column, 2)
        self.assertIsNone(fn.clauses[0].label)
        self.assertEqual(fn.clauses[1].expression, "result ≡ x // comment")
        for item in (fn, fn.signature, *fn.clauses):
            span = item.span
            self.assertEqual(source[span.start.offset : span.end.offset], item.text)

    def test_ignores_comments_and_literals_that_look_like_code(self):
        source = r"""
            // pub fn hidden() ensures { false } ;
            /* } /* two levels */ fn fake() { */
            pub /* skip */ fn real() -> u8
                ensures /* label */ named {
                    result /* } */ ≡ 2 // } requires {
                }
            {
                let x = "unhelpful \" } fn appears() {}";
                let y = r##" } "# fn other() {"##;
                let z = '}';
                let brace = b'\x7d';
                let quote = '\u{27}';
                // ensures { false }
                2
            }
            fn tail() ;
        """
        real, tail = parse(source)
        self.assertEqual((real.name, tail.name), ("real", "tail"))
        self.assertEqual(real.clauses[0].label, "named")
        self.assertEqual(real.clauses[0].expression, "result /* } */ ≡ 2 // } requires {")
        self.assertNotIn("let x", real.text)

    def test_preserves_nested_terms_and_spec_applications(self):
        (fn,) = parse("pub fn f() ensures { specs.first {a, b} [x] (g 1) } ;")
        self.assertEqual(fn.clauses[0].expression, "specs.first {a, b} [x] (g 1)")

    def test_unnamed_clauses_preserve_multiplicity(self):
        (fn,) = parse("fn f() ensures { true } ensures { true } ;")
        self.assertEqual(len(fn.clauses), 2)
        self.assertEqual(fn.clauses[0], fn.clauses[1])
        self.assertNotEqual(fn.clauses[0].span, fn.clauses[1].span)

    def test_rejects_invalid_or_unsupported_shapes_with_locations(self):
        invalid = {
            "// no headers\n": "at least one",
            "use x::{a,b; fn f();": "expected '}'",
            "mod hidden { fn f(); }": "unsupported top-level",
            "fn f<T>(a: T) {}": "expected '('",
            "#[cfg(debug)] pub fn f();": "expected ']'",
            "fn f(x: u8, x: u8);": "duplicate parameter",
            "fn f(x u8) {}": "expected ':'",
            "fn f(x: &u8) {}": "type name",
            "fn f() -> ;": "type name",
            "fn f() -> (u8, u8;": "expected ')'",
            "fn f() -> u8": "provider stub",
            "fn f() ensures { true }": "provider stub",
            "fn f() ensures x y {};": "clause label",
            "fn f() ensures { /* empty */ };": "empty ensures",
            "fn f() requires { a ] };": "expected '}'",
            "fn f() ensures { true ;": "unclosed '{'",
            "fn f() { (1, 2 }": "expected ')'",
            "fn f() { /*": "unclosed block comment",
            "fn f() { */ }": "unexpected block comment terminator",
            'fn f() { "}': "quoted literal",
            'fn f() { r#"x" }': "raw string",
            "fn f() { 1 }\x00": "control character",
            "fn f() {} fn f();": "duplicate function",
            "fn f() ensures x { a } ensures x { b };": "duplicate ensures",
            "fn f() {} impl X {}": "unsupported top-level",
            "fn f(x:" + "(" * 70 + "u8);": "type nesting",
        }
        for source, message in invalid.items():
            with self.subTest(source=source):
                with self.assertRaisesRegex(ContractError, r"^case\.rt:\d+:\d+: ") as err:
                    parse(source, "case.rt")
                self.assertIn(message, str(err.exception))


class DiffTests(unittest.TestCase):
    def test_changed_file_directives_apply_to_each_function(self):
        before = parse(MATH)
        for old, new, field in (
            ("#![total]", "", "crate_attributes"),
            ("Example.Float", "Other.Float", "ghost_imports"),
            ("single, double", "single, half", "ghost_imports"),
            ("single, double", "double, single", "ghost_imports"),
        ):
            with self.subTest(new=new):
                changes = compare(before, parse(MATH.replace(old, new)))
                self.assertEqual([change.name for change in changes], ["normalize", "pass"])
                self.assertTrue(all(change.fields == (field,) for change in changes))

    def test_context_formatting_is_ignored_but_precision_is_compared(self):
        before = parse(MATH)
        reformatted = (
            MATH.replace("#![total]", "#![ total ]")
            .replace("Example.Float", "Example /* spec */ . Float")
            .replace("MaybeNan < /* precision */ f64 >", "MaybeNan<f64>")
        )
        self.assertEqual(compare(before, parse(reformatted)), ())
        (change,) = compare(before, parse(reformatted.replace("f64", "f32")))
        self.assertEqual(change.name, "pass")
        self.assertEqual(change.fields, ("parameters", "return_type"))

    def test_layout_imports_comments_bodies_and_function_order_are_ignored(self):
        before = """
            use foo::bar;
            #[total] pub fn a(x: u8) -> (u8, u8)
              ensures exact { result.0 ≡ x + 1 }
            { (x + 1, 0) }
            fn b() {}
        """
        after = """
            fn b();
            #[total]
            pub fn a(x:u8,) -> (u8,u8,)
              ensures exact { result.0≡x/* comment */+1 };
        """
        self.assertEqual(compare(parse(before), parse(after)), ())

    def test_changed_signature_components(self):
        before = parse("#[total] pub fn f(x: u8, y: u16) -> u32;")
        after = parse("fn f(y: u16, z: u16) -> u16;")
        (change,) = compare(before, after)
        self.assertEqual(change.fields, ("public", "attributes", "parameters", "return_type"))

    def test_changes_are_reported_in_name_order(self):
        before = parse("fn zebra() {} fn apple() {}")
        after = parse("fn apple() ensures { result ≡ 0 }; fn mango();")
        changes = compare(before, after)
        self.assertEqual(
            [(c.name, c.kind) for c in changes],
            [("apple", "modified"), ("mango", "added"), ("zebra", "removed")],
        )
        self.assertEqual(changes[0].fields, ("ensures",))
        self.assertIsNone(changes[1].before)
        self.assertIsNone(changes[2].after)

    def test_syntactic_changes_are_not_simplified(self):
        for old, new in [
            ("x + 1", "1 + x"),
            ("x < 2", "x ≤ 1"),
            ("x + y", "(x + y)"),
            ("a /* separator */ b", "ab"),
            ("a <= b", "a < = b"),
            ('"a b"', '"ab"'),
        ]:
            with self.subTest(old=old, new=new):
                left, right = (parse(f"fn f() requires {{ {t} }};") for t in (old, new))
                (change,) = compare(left, right)
                self.assertEqual(change.fields, ("requires",))

    def test_clause_order_labels_and_repetitions_matter(self):
        base = parse("fn f() requires { x } ensures one { a } ensures two { b };")
        for clauses, field in [
            ("ensures one {a} requires {x} ensures two {b}", "clause_order"),
            ("requires {x} ensures two {b} ensures one {a}", "ensures"),
            ("requires {x} ensures one {a} ensures other {b}", "ensures"),
            ("requires {x} ensures one {a} ensures two {b} ensures {b}", "ensures"),
        ]:
            with self.subTest(clauses=clauses):
                (change,) = compare(base, parse("fn f() " + clauses + ";"))
                self.assertEqual(change.fields, (field,))

    def test_duplicate_names_in_combined_input_are_rejected(self):
        functions = parse("fn f() {}")
        with self.assertRaisesRegex(ContractError, "unique function names"):
            compare(functions + functions, functions)


class MarkdownCommandTests(unittest.TestCase):
    def test_public_reference_uses_header_spans_and_source_order(self):
        example = (HERE / BEFORE).read_bytes()
        result = run("markdown", BEFORE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, run("markdown", str(HERE / BEFORE)).stdout)
        self.assertEqual(result.stdout, run("markdown", "-", data=example).stdout)
        reference = result.stdout.decode("utf-8")
        self.assertLess(reference.index("## `reserve`"), reference.index("## `capacity`"))
        self.assertIn("Source lines 2–5", reference)
        self.assertIn("Source lines 10–12", reference)
        self.assertIn("pub fn reserve(used: u8, extra: u8) -> u8", reference)
        self.assertIn("requires room { used + extra ≤ 16 }", reference)
        self.assertIn("ensures exact { result ≡ used + extra }", reference)
        self.assertNotIn("    16\n", reference)

    def test_private_helpers_and_bodies_are_not_exported(self):
        source = """fn helper() { 17 }
pub fn visible(x: u8) -> u8
    requires {
        // ``` [not a link](#header) | **not emphasis**
        x ≤ 16
    }
    ensures { result ≡ x }
    ensures { result ≡ x }
{ helper() + 4321 }
"""
        result = run("markdown", "-", data=source.encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        reference = result.stdout.decode("utf-8")
        self.assertNotIn("helper", reference)
        self.assertNotIn("4321", reference)
        self.assertEqual(reference.count("ensures { result ≡ x }"), 2)
        self.assertIn("            // ``` [not a link](#header) | **not emphasis**", reference)

    def test_whole_file_reference_marks_methods_and_skips_other_items(self):
        source = b"pub struct Counter {}\nimpl Counter { pub fn value(&self) -> u8 { 42 } }"
        result = run("markdown", "--whole-file", "-", data=source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"Counter::value", result.stdout)
        self.assertIn(b"Source line 2.", result.stdout)
        self.assertNotIn(b"struct Counter", result.stdout)
        self.assertNotIn(b"42", result.stdout)

    def test_empty_exports_and_malformed_file(self):
        private = run("markdown", "-", data=b"fn helper() {}")
        self.assertEqual(private.returncode, 0, private.stderr)
        self.assertIn(b"No public functions.", private.stdout)
        invalid = run("markdown", "-", data=b"pub fn ok() {}\npub fn bad(")
        self.assertEqual(invalid.returncode, 2)
        self.assertEqual(invalid.stdout, b"")
        self.assertIn(b"-:2:", invalid.stderr)


class CommandTests(unittest.TestCase):
    def test_public_list_and_show_retain_file_context(self):
        result = run("list", "-", "--public", "--json", data=MATH.encode())
        self.assertEqual(result.returncode, 0)
        (summary,) = json.loads(result.stdout)["functions"]
        self.assertEqual(summary["name"], "normalize")
        self.assertEqual(summary["crate_attributes"][0]["name"], "total")
        self.assertEqual(summary["ghost_imports"][0]["names"], ["single", "double"])
        self.assertEqual(summary["ghost_imports"][1]["span"]["start"]["line"], 5)
        full = run("list", "-", data=MATH.encode())
        self.assertEqual(full.returncode, 0)
        self.assertIn(b"#![total] fn pass(x: MaybeNan<f64>) -> MaybeNan<f64>", full.stdout)
        for fn in parse(MATH):
            stub = run("show", "-", fn.name, data=MATH.encode())
            self.assertEqual(stub.returncode, 0)
            self.assertEqual(parse(stub.stdout.decode()), (fn,))

    def test_unsupported_private_generic_cannot_hide_behind_public_filter(self):
        invalid = MATH.replace("MaybeNan<f64>", "MaybeNan<T>").encode()
        result = run("list", "-", "--public", "--json", data=invalid)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"expected f32 or f64", result.stderr)

    def test_diff_reports_context_edits_and_import_scope(self):
        prefix = b"#![total]\nghost { from Example.Float use single };\n"
        revision = prefix + (HERE / BEFORE).read_bytes()
        result = run("diff", BEFORE, "-", data=revision)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"+    1  #![total]", result.stdout)
        self.assertIn(b"+    2  ghost { from Example.Float use single };", result.stdout)
        self.assertIn(b"imported definitions", result.stdout)
        report = run("diff", BEFORE, "-", "--json", data=revision)
        self.assertEqual(report.returncode, 1)
        info = json.loads(report.stdout)
        self.assertIn("imported definitions", info["import_scope"])
        self.assertEqual(info["count"], 2)
        for change in info["changes"]:
            self.assertEqual(change["fields"], ["crate_attributes", "ghost_imports"])
            self.assertEqual(change["before"]["ghost_imports"], [])
            self.assertEqual(change["after"]["ghost_imports"][0]["module"], "Example.Float")

    def test_lists_compact_summaries(self):
        result = run("list", PROVIDER)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"pub fn reserve(used: u8, extra: u8) -> u8", result.stdout)
        self.assertIn(b"1 requires, 1 ensures  [stub]", result.stdout)
        self.assertEqual(result.stderr, b"")

    def test_show_emits_a_reusable_stub(self):
        result = run("show", BEFORE, "reserve")
        self.assertEqual(result.returncode, 0)
        (fn,) = parse(result.stdout.decode())
        self.assertTrue(fn.stub)
        self.assertEqual(fn, parse((HERE / BEFORE).read_text(encoding="utf-8"))[0])

    def test_json_preserves_original_text_and_locations(self):
        data = "pub fn f()\r\n  ensures { result ≡ 0 }\r\n{ 0 }".encode()
        result = run("--json", "show", "-", "f", data=data)
        self.assertEqual(result.returncode, 0)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema"], "rattle-contracts/1")
        self.assertEqual(report["count"], 1)
        (fn,) = report["functions"]
        self.assertFalse(fn["stub"])
        self.assertEqual(fn["text"], data.decode().split("\r\n{")[0])
        self.assertEqual(fn["clauses"][0]["span"]["start"]["line"], 2)
        self.assertNotIn("_tokens", fn["clauses"][0])

    def test_public_filter_applies_to_both_sides(self):
        data = (HERE / BEFORE).read_bytes().replace(b"pub fn reserve", b"fn reserve")
        public = run("list", "-", "--json", "--public", data=data)
        self.assertEqual(json.loads(public.stdout)["count"], 1)
        change = run("--public", "diff", BEFORE, "-", "--json", data=data)
        self.assertEqual(change.returncode, 1)
        (record,) = json.loads(change.stdout)["changes"]
        self.assertEqual(record["kind"], "removed")
        self.assertIsNone(record["after"])
        self.assertEqual(record["before"]["name"], "reserve")

    def test_diff_status_and_annotated_text(self):
        same = run("diff", BEFORE, PROVIDER)
        self.assertEqual(same.returncode, 0)
        self.assertIn(b"No signature or contract changes.", same.stdout)
        changed = run("diff", BEFORE, AFTER)
        self.assertEqual(changed.returncode, 1)
        self.assertIn(b"@@ reserve modified (requires, ensures) @@", changed.stdout)
        self.assertIn(b"-    4  requires room", changed.stdout)
        self.assertIn(b"+    6  ensures upper", changed.stdout)
        self.assertNotIn(b"capacity", changed.stdout)

    def test_diff_reports_additions_removals_and_header_changes(self):
        revision = b"fn reserve(used: u16) -> u16; pub fn bonus() -> u8 { 1 }"
        result = run("diff", BEFORE, "-", data=revision)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"@@ bonus added @@", result.stdout)
        self.assertIn(b"@@ capacity removed @@", result.stdout)
        self.assertIn(
            b"@@ reserve modified (public, attributes, parameters, return_type,", result.stdout
        )
        self.assertIn(b"fn reserve(used: u16) -> u16", result.stdout)

    def test_empty_filter_is_distinct_from_unparseable_source(self):
        result = run("--json", "list", "-", "--public", data=b"fn private() {}")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["functions"], [])

    def test_json_diff_includes_full_before_and_after(self):
        result = run("diff", BEFORE, AFTER, "--json")
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["count"], 1)
        (change,) = report["changes"]
        self.assertEqual(change["fields"], ["requires", "ensures"])
        for side, bound in (("before", "16"), ("after", "15")):
            fn = change[side]
            self.assertEqual(fn["signature"]["return_type"], "u8")
            self.assertEqual(fn["clauses"][0]["expression"], f"used + extra ≤ {bound}")

    def test_errors_exit_two_without_partial_output(self):
        for args, data, diagnostic in [
            (["show", BEFORE, "absent"], b"", b"no matching function"),
            (["list", "no-such-file.rt"], b"", b"no-such-file.rt"),
            (["list", "-"], b"\xff", b"utf-8"),
            (["list", "-", "--public"], b"pub fn ok() {} fn broken(", b"-:1:"),
            (["diff", "-", "-"], b"", b"only one"),
            (["diff", BEFORE, "-"], b"pub fn x() \n  ensures {", b"-:2:11:"),
            (["diff", BEFORE], b"", b"NEW"),
        ]:
            with self.subTest(args=args):
                result = run(*args, "--json", data=data)
                self.assertEqual(result.returncode, 2)
                self.assertIn(diagnostic, result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)
                self.assertEqual(result.stdout, b"")



WHOLE = """\
#![never_panics]
use std::vec::*;
ghost { from std.List use map };
ghost {
    from specs.A use x' -- it's a } comment
};

const OPEN: char = '{';

pub struct Heap<'a, T: Ord> {
    items: &'a [T],
    ghost ordered: { specs.heap items },
}

impl<'a, T: Ord> Heap<'a, T> {
    #[inline(always)]
    #[total]
    pub(crate) fn get<const N: usize>(&self, at: usize) -> Option<&'a T>
        where T: Copy
        requires { at < length self.items } // a } comment
        requires* owned { specs.owns self }
        ensures result_ok { {- } -} result ≡ specs.get' self.items at }
        total_if { b'{' ≡ b'{' }
        panics_only_if { ⊥ }
    {
        match spec { _ => None }
    }
}

mod inner {
    async fn wait(ghost limit: { ℕ }, n: u8) canceled { n ≡ 0 } {}
    #[cfg(unix)] fn same() {}
    #[cfg(windows)] fn same() {}
}
"""


class WholeFileTests(unittest.TestCase):
    def test_unfinished_declarations_are_located_errors(self):
        for fragment in ("fn", "pub", "pub fn", "pub(crate)", "async", "unsafe", "extern",
                         "pub extern", "pub extern \"C\" fn", "mod a { pub }"):
            with self.subTest(fragment), self.assertRaisesRegex(ContractError, r"^draft\.rt:1:\d+: "):
                outline(fragment, "draft.rt")

    def test_reads_methods_generics_and_every_clause_kind(self):
        functions, others = outline(WHOLE, "heap.rt")
        method = functions[0]
        self.assertEqual(method.name, "impl<'a, T: Ord> Heap<'a, T>::get")
        self.assertEqual(
            [(c.kind, c.label) for c in method.clauses],
            [
                ("requires", None),
                ("requires*", "owned"),
                ("ensures", "result_ok"),
                ("total_if", None),
                ("panics_only_if", None),
            ],
        )
        self.assertEqual(method.signature.return_type, "Option<&'a T>")
        self.assertEqual(method.signature.parameters[1], Parameter("at", "usize"))
        self.assertIn("generics <const N: usize>", method.signature.attributes)
        self.assertEqual(
            [f.name for f in functions[1:]], ["inner::wait", "inner::same", "inner::same #2"]
        )
        self.assertEqual(
            [d.kind for d in others],
            ["mark", "use", "ghost", "ghost", "const", "struct", "impl", "mod"],
        )

    def assert_change(self, before, after, functions, others):
        self.assertEqual(WHOLE.count(before), 1)
        old, new = outline(WHOLE), outline(WHOLE.replace(before, after))
        self.assertEqual([c.fields for c in compare(old[0], new[0])], functions)
        self.assertEqual(
            [(change, d.kind) for change, d in compare_declarations(old[1], new[1])], others
        )

    def test_reports_each_kind_of_edit(self):
        self.assert_change("at < length", "at ≤ length", [("requires",)], [])
        self.assert_change("{ ⊥ }", "{ ⊤ }", [("panics_only_if",)], [])
        self.assert_change("requires* owned", "requires owned", [("requires", "requires*")], [])
        self.assert_change("T: Copy", "T: Clone", [("attributes",)], [])
        self.assert_change("specs.heap items", "⊤", [], [("modified", "struct")])
        self.assert_change(
            "std.List use map",
            "std.Vec use map",
            [],
            [("removed", "ghost"), ("added", "ghost")],
        )
        self.assert_change("never_panics", "total", [], [("removed", "mark"), ("added", "mark")])

    def test_ignores_bodies_comments_and_layout(self):
        self.assert_change("_ => None", "_ => Some(1)", [], [])
        self.assert_change("it's a } comment", "changed", [], [])
        self.assert_change("{- } -} ", "", [], [])
        self.assert_change("requires { at", "requires {\n  at", [], [])

    def test_broken_files_still_fail_with_a_location(self):
        for source in ("fn f() {", "fn f() }", "impl A { fn f() {}", "fn f() ensures { x {}"):
            with self.subTest(source), self.assertRaisesRegex(ContractError, r"^a\.rt:1:\d+: "):
                outline(source, "a.rt")

    def test_strict_mode_is_unchanged(self):
        with self.assertRaises(ContractError):
            parse(WHOLE)


if __name__ == "__main__":
    unittest.main()
