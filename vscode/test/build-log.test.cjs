'use strict'

const assert = require('node:assert/strict')
const { test } = require('node:test')
const { execFileSync } = require('node:child_process')
const fs = require('node:fs/promises')
const path = require('node:path')
const { tmpdir } = require('node:os')
const { parseBuildLog, matchClause, importBuildLog, registerBuildLogCommands } = require('../src/build-log')
const fixtures = path.resolve(__dirname, '../../goals/fixtures')

const read = file => fs.readFile(path.join(fixtures, file), 'utf8')

test('the distance compiler log matches its named guarantee rather than its function header', async () => {
  const text = await read('distance-bad/src/lib.rt')
  const [goal] = parseBuildLog(await read('distance.log'))
  assert.deepEqual({ fn: goal.function, path: goal.path, name: goal.name, line: goal.line, declaration: goal.declaration }, {
    fn: 'distance', path: 'distance-bad/src/lib.rt', name: 'returns-clause-case2', line: 6, declaration: 2,
  })
  const span = matchClause(goal, text)
  assert.equal(text.slice(span.start, span.end), 'case2')
  assert.equal(text.slice(0, span.start).split('\n').length, 6)
})

test('wrapped goals retain their own names, lines and file, without inheriting another diagnostic', async () => {
  const wrapped = await read('wrapped.log')
  const goals = parseBuildLog(wrapped + '\n' + await read('earliest.log'))
  assert.deepEqual(goals.map(g => [g.function, g.path, g.name, g.line]), [
    ['sample', 'src/sample.rt', 'lower', 7],
    ['sample', 'src/sample.rt', 'upper', 8],
  ])
  const text = 'fn sample() ensures lower { true } ensures upper { true } {}'
  assert.deepEqual(goals.map(g => {
    const span = matchClause(g, text)
    return text.slice(span.start, span.end)
  }), ['lower', 'upper'])
})

test('a real log matches functions in a module and the goals of an early return', async () => {
  const text = await read('modules/src/header.rt')
  const goals = parseBuildLog(await read('modules.log'))
  assert.deepEqual(goals.map(goal => {
    const span = matchClause(goal, text)
    return [goal.function, goal.name, text.slice(0, span.start).split('\n').length, text.slice(span.start, span.end)]
  }), [
    ['header-half', 'returns-then-stop-clause-small', 3, 'small'],
    ['header-half', 'returns-then-stop-clause-same', 4, 'same'],
    ['header-half', 'returns-clause-small', 3, 'small'],
    ['header-half', 'returns-clause-same', 4, 'same'],
    ['header-count', 'returns-clause-known', 13, 'known'],
  ])
})

test('goals that proofs/ does not answer are read too', () => {
  const [goal] = parseBuildLog("error: `header-half` has goals that proofs/ doesn't answer\n --> a.rt:2:1\n    goal returns-clause-same, line 9 : ⟦true⟧\n")
  assert.deepEqual([goal.function, goal.path, goal.name], ['header-half', 'a.rt', 'returns-clause-same'])
})

test('a later diagnostic location cannot retroactively bind a goal, and malformed line numbers are ignored', () => {
  const text = [
    "error: `sample` has goals that its tactic doesn't prove",
    ' --> missing.rt:0:1',
    '    goal first, line 5 : ⟦true⟧',
    ' --> unrelated.rt:1:1',
    '    goal invalid, line 9007199254740992 : ⟦true⟧',
    '    goal second, line 6 : ⟦true⟧',
  ].join('\n')
  const goals = parseBuildLog(text)
  assert.deepEqual(goals.map(goal => [goal.name, goal.path, goal.line]), [
    ['first', undefined, 5],
    ['second', undefined, 6],
  ])
})

test('repeated functions need the reported declaration when a label is ambiguous', () => {
  const text = 'mod a {\nfn same() ensures case2 { true } {}\n}\nmod b {\nfn same() ensures case2 { true } {}\n}\n'
  const goal = { function: 'same', name: 'returns-clause-case2', declaration: 5 }
  assert.equal(matchClause(goal, text).start, text.lastIndexOf('case2'))
  assert.equal(matchClause({ ...goal, declaration: 8 }, text), undefined)
  assert.equal(matchClause({ ...goal, function: 'other' }, text), undefined)
  assert.equal(matchClause({ ...goal, name: 'returns-clause-unknown' }, text), undefined)
})

test('exact file paths, missing source files and untrusted paths retain separate log locations', async t => {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'rattle-log-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  for (const folder of ['module-a', 'module-b']) {
    await fs.mkdir(path.join(root, folder))
    await fs.writeFile(path.join(root, folder, 'lib.rt'), 'fn same() ensures kept { true } {}')
  }
  const log = path.join(root, 'build.log')
  const entry = file => 'error: `same` has goals that its tactic doesn\'t prove\n --> ' + file +
    ':1:1\n    goal returns-clause-kept, line 1 : ⟦true⟧\n'
  await fs.writeFile(log, ['module-b/lib.rt', 'module-a/lib.rt', 'missing/lib.rt', '../other.rt'].map(entry).join(''))
  const { diagnostics } = await importBuildLog(log, root)
  assert.equal(diagnostics.length, 4)
  const canonicalRoot = await fs.realpath(root)
  assert.equal(diagnostics[0].file, path.join(canonicalRoot, 'module-b/lib.rt'))
  assert.equal(diagnostics[1].file, path.join(canonicalRoot, 'module-a/lib.rt'))
  assert.deepEqual(diagnostics.slice(2).map(d => d.file), [log, log])
  for (const item of diagnostics) {
    assert.match(item.message, /unverified/i)
    assert.match(item.message, /:1/)
  }
})

test('an out-of-root symlink cannot turn a log path into a source match', async t => {
  const parent = await fs.mkdtemp(path.join(tmpdir(), 'rattle-log-link-'))
  t.after(() => fs.rm(parent, { recursive: true, force: true }))
  const root = path.join(parent, 'project')
  await fs.mkdir(root)
  const outside = path.join(parent, 'outside.rt')
  await fs.writeFile(outside, 'fn same() ensures kept { true } {}')
  try {
    await fs.symlink(outside, path.join(root, 'link.rt'))
  } catch (error) {
    if (error.code === 'EPERM') return t.skip('symlinks unavailable on this host')
    throw error
  }
  const log = path.join(root, 'build.log')
  await fs.writeFile(log, "error: `same` has goals that its tactic doesn't prove\n --> link.rt:1:1\n    goal returns-clause-kept, line 1 : ⟦true⟧\n")
  const { diagnostics: [warning] } = await importBuildLog(log, root)
  assert.equal(warning.file, log)
  assert.match(warning.message, /no unique clause match/)
})

test('a pipe or a folder in place of the log is refused without waiting', { skip: process.platform === 'win32', timeout: 5000 }, async t => {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'rattle-log-pipe-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const pipe = path.join(root, 'build.log')
  execFileSync('mkfifo', [pipe])
  await assert.rejects(importBuildLog(pipe, root), /not regular/)
  await assert.rejects(importBuildLog(root, root), /not regular/)
})

test('the registered command imports and clears its own diagnostics, and cancellation preserves them', async () => {
  const callbacks = new Map(), messages = [], markers = new Map(), prompts = []
  const subscriptions = []
  const uri = fsPath => ({ fsPath, scheme: 'file' })
  class Range {
    constructor(startLine, startCharacter, endLine, endCharacter) {
      Object.assign(this, { startLine, startCharacter, endLine, endCharacter })
    }
  }
  const vscode = {
    Uri: { file: uri }, Range,
    DiagnosticSeverity: { Warning: 1 },
    Diagnostic: class { constructor(range, message, severity) { Object.assign(this, { range, message, severity }) } },
    Location: class { constructor(uri, range) { Object.assign(this, { uri, range }) } },
    DiagnosticRelatedInformation: class { constructor(location, message) { Object.assign(this, { location, message }) } },
    commands: { registerCommand(name, callback) {
      callbacks.set(name, callback)
      return { dispose() { callbacks.delete(name) } }
    } },
    workspace: { getWorkspaceFolder() { return { uri: uri(fixtures) } } },
    languages: { createDiagnosticCollection(name) {
      assert.equal(name, 'rattlestack-build-log')
      return {
        clear() { markers.clear() },
        set(target, entries) { markers.set(target.fsPath, entries) },
        dispose() { markers.clear() },
      }
    } },
    window: {
      async showOpenDialog(options) {
        assert.equal(options.canSelectMany, false)
        return prompts.shift()
      },
      showInformationMessage(message) { messages.push(message) },
      showErrorMessage(message) { assert.fail(message) },
    },
  }
  registerBuildLogCommands(vscode, { subscriptions })
  prompts.push([uri(path.join(fixtures, 'distance.log'))], [uri(fixtures)])
  const importLog = callbacks.get('rattle.importBuildLog')
  await importLog()
  assert.equal(prompts.length, 0)
  const [warning] = markers.get(await fs.realpath(path.join(fixtures, 'distance-bad/src/lib.rt')))
  assert.match(warning.source, /saved build log, unverified/)
  assert.equal(warning.range.startLine, 5)
  assert.equal(warning.range.startCharacter, 12)
  assert.equal(warning.range.endCharacter, 17)
  assert.equal(warning.relatedInformation[0].location.uri.fsPath, path.join(fixtures, 'distance.log'))
  assert.equal(warning.relatedInformation[0].location.range.startLine, 19)
  assert.match(messages[0], /Imported 1 unverified goal/)
  prompts.push(undefined)
  await importLog()
  assert.equal(markers.size, 1)
  callbacks.get('rattle.clearBuildLog')()
  assert.equal(markers.size, 0)
  for (const item of subscriptions) item.dispose()
  assert.equal(callbacks.size, 0)
})
