# Would a library update affect my code?

A release can keep the same function and change what a caller can rely on. Try the built-in example in a Python 3.11+ virtual environment.

```sh
python3 -m pip install "rattle-init[preview]==0.20.0"
rattle-stack preview --demo
```

Already have Init 0.20.0? Installing `rattle-contracts==0.4.0` in the same environment supplies the optional reader. Preview works offline after installation.

## The same code, a different guarantee

Both versions of `reserve` return `used + extra`. Only the **contract** changes. The old limit was 16 and the new limit is 15. The new return value may also be one larger than the requested total.

| Caller | Old promise | New promise |
| --- | --- | --- |
| `reserve(15, 1)` | This call is allowed. | The input exceeds the new limit. |
| `reserve(4, 2)` | The result must be 6. | The caller must allow 6 or 7. |

Our [consumer test](https://github.com/rattle-stack/tools/blob/main/ci/upgrade_consumer.py) builds that second caller. It checks the original guarantee, requires a specific proof failure after replacing the package, then verifies a repaired caller. Run `python ci/upgrade_consumer.py --prepare-only` from the Tools checkout with Init and Contracts installed to create both local releases without running Bazel. Omit the flag on a trusted Linux toolchain with Goals installed to repeat the proof checks.

## Compare local packages

Use two release folders produced by [rattle-pack](https://github.com/rattle-stack/tools/blob/main/init/PACKAGES.md). Keep each local catalog beside its own ZIP. The comparison requires the same module, different versions and a complete list of file digests.

```sh
rattle-stack preview old/catalog.json new/catalog.json
rattle-stack preview old/catalog.json new/catalog.json --project caller --json
```

The optional project check requires the original release to match the selected exports and pin in a valid `rattle.lock`. It lists possible references to modified or removed functions and changed crate names in `src/lib.rt`. Treat these as places to look. An alias or another source file may hide a use, and comments may match.

## Compare published Core releases

Save `core.json` and the named source ZIP from [0.1.0](https://github.com/rattle-stack/core/releases/tag/v0.1.0) and [0.2.0](https://github.com/rattle-stack/core/releases/tag/v0.2.0) under `old/` and `new/`. HTTPS catalogs always require an explicit local ZIP. The CLI never follows their URLs.

```sh
rattle-stack preview old/core.json new/core.json \
  --before-zip old/rattlestack-core-0.1.0.zip \
  --after-zip new/rattlestack-core-0.2.0.zip
```

That example reports 20 unchanged public declarations and five additions. For a catalog verified against a trusted [offline registry snapshot](https://rattle-stack.github.io/registry/registry-snapshot.zip), use an extracted `index.json` with its sibling `modules/` directory and specify both versions.

```sh
rattle-stack --index mirror/index.json preview core-binary@0.1.0 core-binary@0.2.0 \
  --before-zip old/rattlestack-core-0.1.0.zip \
  --after-zip new/rattlestack-core-0.2.0.zip
```

Every mode compares **the whole module**, including packages beyond the selected target. An offline mirror checks the saved index at the time it was captured. Download fresh metadata to learn about later withdrawals.

## Reading the result

- The CLI checks both ZIP digests, all member digests, layout and literal module identities in memory. A checksum only binds an archive to its catalog. Get the catalog or index from a source you trust.
- `exports` records changes to the library names, target labels, crates, dependencies and example symbols. An author can remove a target without removing its source.
- `functions` matches declarations marked `pub` by file path and name. The reader counts restricted visibility too. Moves appear as a removal and an addition. It cannot resolve a re-export, determine whether a module is reachable or identify all trait API changes.
- `context` records changes such as imports and type declarations. `files` includes every changed file in the archives, even if only a function body or proof changed. A textual difference alone cannot establish whether a caller works. Build and verify the actual caller before upgrading.
- Exit 0 means the comparison finished. A missing reader, invalid input or unsupported syntax returns 2. With `--json`, success produces a single `rattle-preview/1` record and failure reports an error without partial findings. Source text in a report can be sensitive. Review it before sharing.
