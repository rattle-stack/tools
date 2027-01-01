# Timing leaks

A proof says what a function returns. It does not say how long the function takes, and the time can give a
key away. `timing_leaks.py` runs a compiled program with six different secrets under Valgrind and lists every
instruction address and memory address. It passes only if the lists are the same and no division ran in the
code under test.

It is one Python file. It needs Linux on x86-64, Python 3.11, Valgrind and `objdump`. The program must be
linked statically and keep its function names, as Rattle programs do.

## Use it

Write a program that uses the secret in every way a caller would:

```rust
static SECRET: [u8; 32] = *b"RATTLESTACK-TIMING-SECRET-BYTES!";

fn main() {
    let secret = *core::hint::black_box(&SECRET);
    core::hint::black_box(my_library::tag(&secret, b"message"));
}
```

```sh
python3 timing_leaks.py --crate my_library:: ./program
```

A leak names the function and the instruction:

```text
leaky: a jump depends on the secret in leaky::same, at 51c2: jne 51e9 <leaky::same+0x39> (secret 'ones')
```

| Exit code | Meaning |
| --- | --- |
| 0 | No difference in any program |
| 1 | A difference or a division was found |
| 2 | A program could not be tested, which is never a pass |

Code 2 covers a marker that is missing or taken apart, a crash, a panic, a timeout, a program that is not
repeatable, and a program that did not read all of the secret. `--help` lists the options for other markers,
lengths, secrets and entry functions, and `--json` is for other tools.

**A division is a question, not a verdict.** The test cannot see which numbers are divided. If you have read
that they are public, such as a length, name the function with `--public-division`.

**A branch on a public answer is reported too.** If a function returns "valid" for some secrets and "invalid"
for others, pick secrets with `--secret` that give the same answer.

## See what the secrets never reached

"No difference" says nothing about code that did not run. Add `--coverage` to list it:

```text
sealing: 20 of 20 functions ran, and 13 of 240 branches went both ways. 142 went one way and only panic on the other, and 58 never ran
sealing: always went on: crypto::aead::open_in_place, at 181b3: jb     181bb <crypto::aead::open_in_place+0x2b>
```

It names the functions in the `--crate` code that never ran and the branches that always went the same way,
over all secrets together. Branches whose other side only panics, such as bounds checks, are counted and not
listed. `--json` has those too.

It reads the compiled program, so a function that the compiler inlined counts as part of its caller, and one
that it left out is not listed. A debug build keeps more of them apart. The exit code stays the same.

## Check that your test can fail

Break the library on purpose, keep its answers right, and run the test again. It should be caught. Doing that
to 13 libraries of RattleStack Core in 18 ways [found two gaps](https://github.com/rattle-stack/core/pull/66).
Both came from the inputs:

- **The first difference is always at the same byte.** None of the six secrets starts with a 7, so a comparison
  with `[7u8; 32]` that stops early stops at byte 0 every time. Compare with zeros, or let the secret choose
  which byte is wrong:

```rust
let mut forged = tag;
for i in 0..32 { forged[i] = tag[i] ^ ((i as u8 == secret[0] % 32) as u8); }
```

- **A rare case that no secret reaches**, such as the last reduction of a sum. Choose the other inputs so that
  one of the six secrets reaches it. `--coverage` helps to find such branches.

Two secrets can also turn into the same key. `secret[i] ^ secret[i + 16]` is zero for the secret of zeros and
for the secret of ones.

## What it does not show

This is a test, not a proof. It covers the secrets and lengths that ran, in the build that ran. For each
secret it reports only the first difference. It does not cover other instructions whose time depends on their
operands, caches shared with other programs, speculation, power use, or secrets that stay in memory.

## On every change, in GitHub Actions

Build your test programs first, then:

```yaml
- uses: rattle-stack/tools/timing@main
  with:
    programs: |
      out/timing_tag
      out/timing_seal
    options: --crate my_library::
```

It needs an x86-64 Ubuntu runner, and installs Valgrind if it is missing. Put a commit in place of `main` to
keep the version fixed.

## Where it comes from

[RattleStack Core](https://github.com/rattle-stack/core/tree/main/timing) has tested its cryptography libraries
this way since before this tool had a folder of its own. Its test programs are good ones to copy, and three of them
leak on purpose.

## Tests

```sh
python3 timing/test_timing_leaks.py
```

They assemble small programs that leak, and some that do not, and run them. Without Valgrind and binutils
only the other tests run.
