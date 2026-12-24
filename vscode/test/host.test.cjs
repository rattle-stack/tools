'use strict'

const assert = require('node:assert/strict')
const { test } = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const manifest = require('../package.json')
const { MAX_LENGTH } = require('../src/scan')

const active = { isCancellationRequested: false }
const stopped = { isCancellationRequested: true }

function document(text, languageId = 'rattle') {
  const doc = {
    uri: { scheme: 'untitled' }, text, languageId, version: 1, reads: 0,
    getText() { this.reads++; return this.text },
    get lineCount() { return this.text.split('\n').length },
    lineAt(line) {
      return { range: { end: { line, character: this.text.split('\n')[line].replace(/\r$/, '').length } } }
    },
    positionAt(offset) {
      const lines = this.text.slice(0, offset).split('\n')
      return { line: lines.length - 1, character: lines.at(-1).length }
    },
    offsetAt(pos) {
      return this.text.split('\n').slice(0, pos.line).reduce((n, s) => n + s.length + 1, pos.character)
    },
    change(next) { this.text = next; this.version++ },
  }
  return doc
}

function host(...documents) {
  const providers = new Map(), events = new Map(), markers = new Map(), timers = new Map()
  const settings = new Map()
  const context = { subscriptions: [] }
  let disposed = false
  const languages = {
    createDiagnosticCollection(name) {
      assert.equal(name, 'rattlestack-structure')
      return {
        set(uri, problems) { assert.equal(disposed, false); markers.set(uri, Array.from(problems)) },
        delete(uri) { markers.delete(uri) },
        dispose() { disposed = true; markers.clear() },
      }
    },
  }
  for (const name of ['CompletionItem', 'Hover', 'Definition', 'DocumentSymbol', 'DocumentFormattingEdit', 'CodeActions']) {
    languages['register' + name + 'Provider'] = (selector, handler, ...triggers) => {
      assert.equal(selector.language, 'rattle')
      if (name === 'CompletionItem') assert.deepEqual(triggers, ['[', '.', ':'])
      providers.set(name, handler)
      return { dispose() { providers.delete(name) } }
    }
  }
  const workspace = {
    textDocuments: documents,
    getConfiguration(name, uri) {
      assert.equal(name, 'rattle')
      return { get(key, fallback) {
        assert.equal(key, 'structuralDiagnostics')
        return settings.get(uri) ?? fallback
      } }
    },
  }
  for (const name of ['OpenTextDocument', 'ChangeTextDocument', 'CloseTextDocument', 'ChangeConfiguration']) {
    workspace['onDid' + name] = callback => {
      events.set(name, callback)
      return { dispose() { events.delete(name) } }
    }
  }
  const kinds = Object.fromEntries(['Constant', 'Operator', 'Variable', 'TypeParameter', 'Function', 'Struct',
    'Keyword', 'Field', 'Property', 'Reference', 'Class', 'Enum', 'Interface', 'Module'].map((name, i) => [name, i]))
  const vscode = {
    languages, workspace, CompletionItemKind: kinds, SymbolKind: kinds,
    CodeActionKind: { QuickFix: 'quickfix' },
    CodeAction: class { constructor(title, kind) { Object.assign(this, { title, kind }) } },
    WorkspaceEdit: class {
      edits = []
      replace(uri, range, newText) { this.edits.push({ uri, range, newText }) }
    },
    DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2 },
    Range: class { constructor(start, end) { Object.assign(this, { start, end }) } },
    Diagnostic: class { constructor(range, message, severity) { Object.assign(this, { range, message, severity }) } },
    CompletionItem: class { constructor(label, kind) { assert.ok(Number.isInteger(kind)); Object.assign(this, { label, kind }) } },
    Location: class { constructor(uri, range) { Object.assign(this, { uri, range }) } },
    Hover: class { constructor(contents, range) { Object.assign(this, { contents, range }) } },
    MarkdownString: class { appendText(value) { this.literalText = value; return this } },
    DocumentSymbol: class {
      constructor(name, detail, kind, range, selectionRange) {
        assert.ok(Number.isInteger(kind))
        Object.assign(this, { name, detail, kind, range, selectionRange })
      }
    },
    TextEdit: { replace(range, newText) { return { range, newText } } },
  }

  // Load the shipped entrypoint, with only the reviewed module imports and a
  // deterministic timer queue. Never evaluate the strings in test documents.
  const entry = path.resolve(__dirname, '..', manifest.main)
  const api = {
    module: { exports: {} },
    require(id) {
      if (id === 'vscode') return vscode
      assert.ok(['./language', './scan'].includes(id), id)
      return require(path.resolve(path.dirname(entry), id))
    },
    setTimeout(callback, delay) {
      assert.ok(delay > 0)
      const ticket = {}
      timers.set(ticket, callback)
      return ticket
    },
    clearTimeout(ticket) { timers.delete(ticket) },
  }
  vm.runInNewContext(fs.readFileSync(entry, 'utf8'), api, { filename: entry })
  api.module.exports.activate(context)
  return {
    providers, markers, settings, timers, events,
    edit(doc, next) { doc.change(next); events.get('ChangeTextDocument')({ document: doc }) },
    settle() { for (const callback of Array.from(timers.values())) callback() },
    dispose() { for (const subscription of context.subscriptions) subscription.dispose() },
  }
}

test('loads all six providers for Rattle and leaves AnTT and other languages untouched', () => {
  const rt = document('fn f() {}'), proof = document('mod proofs {', 'antt'), js = document('[', 'javascript')
  const h = host(rt, proof, js)
  assert.equal(h.providers.size, 6)
  assert.deepEqual(h.markers.get(rt.uri), [])
  assert.equal(h.markers.size, 1)
  assert.equal(proof.reads + js.reads, 0)
  const syntaxOnly = h.providers.get('DocumentFormattingEdit')
  assert.equal(syntaxOnly.provideDocumentFormattingEdits(proof, {}, active).length, 0)
  assert.equal(proof.reads, 0)
  h.dispose()
  assert.equal(h.providers.size + h.markers.size + h.events.size + h.timers.size, 0)
})

test('on open, debounced edit, settings, close and dispose never leave stale results', () => {
  const h = host()
  const doc = document('// 🐍\r\nfn broken() {\r\n    ]')
  h.events.get('OpenTextDocument')(doc)
  const [diag] = h.markers.get(doc.uri)
  assert.equal(diag.code, 'mismatched-close')
  assert.equal(diag.source, 'RattleStack (structure only)')
  assert.equal(diag.severity, 0)
  assert.deepEqual(diag.range.start, { line: 2, character: 4 })
  assert.deepEqual(diag.range.end, { line: 2, character: 5 })
  h.edit(doc, 'fn fine() {')
  h.edit(doc, 'fn fine() {}')
  assert.equal(h.timers.size, 1)
  h.settle()
  assert.deepEqual(h.markers.get(doc.uri), [])
  assert.equal(doc.reads, 2)
  h.edit(doc, 'fn empty() ensures {} {}')
  h.settle()
  assert.equal(h.markers.get(doc.uri)[0].severity, 1)
  h.edit(doc, 'fn broken(')
  doc.isClosed = true
  h.events.get('CloseTextDocument')(doc)
  h.settle()
  assert.equal(h.markers.size + h.timers.size, 0)
  h.dispose()
})

test('quick fix replaces only the wrong closer and clears its diagnostic', () => {
  for (const [text, wrong, replacement] of [
    ['let slots = [1, 2)', ')', ']'],
    ['let packet = ([1, 2), (3, 4));', ')', ']'],
    ['let slots = ["([", 2)', ')', ']'],
    ['let slots = [1, /* (] } */ 2)', ')', ']'],
  ]) {
    const doc = document(text)
    const h = host(doc)
    const provider = h.providers.get('CodeActions')
    const [diagnostic] = h.markers.get(doc.uri)
    const [action] = provider.provideCodeActions(doc, diagnostic.range, { diagnostics: [diagnostic] }, active)
    assert.equal(action.kind, 'quickfix')
    assert.equal(action.diagnostics[0], diagnostic)
    assert.equal(action.edit.edits.length, 1)
    const [edit] = action.edit.edits
    assert.equal(edit.uri, doc.uri)
    const start = doc.offsetAt(edit.range.start), end = doc.offsetAt(edit.range.end)
    assert.equal(text.slice(start, end), wrong)
    assert.equal(edit.newText, replacement)
    h.edit(doc, text.slice(0, start) + edit.newText + text.slice(end))
    h.settle()
    assert.deepEqual(h.markers.get(doc.uri), [])
    h.dispose()
  }
})

test('quick fix declines stale and ambiguous delimiter diagnostics', () => {
  const doc = document('let slots = [1, 2)')
  const h = host(doc)
  const provider = h.providers.get('CodeActions')
  const [diagnostic] = h.markers.get(doc.uri)
  h.edit(doc, '// moved\n' + doc.text)
  assert.equal(provider.provideCodeActions(doc, diagnostic.range, { diagnostics: [diagnostic] }, active), undefined)
  h.settle()
  assert.equal(provider.provideCodeActions(doc, diagnostic.range, { diagnostics: [diagnostic] }, active), undefined)
  h.edit(doc, 'let slots = ([1, 2)')
  h.settle()
  const [ambiguous] = h.markers.get(doc.uri)
  assert.equal(ambiguous.code, 'mismatched-close')
  assert.equal(provider.provideCodeActions(doc, ambiguous.range, { diagnostics: [ambiguous] }, active), undefined)
  h.dispose()
})

test('diagnostics are configurable per resource, and disabling cancels pending updates', () => {
  const a = document('fn a('), b = document('fn b(')
  const h = host(a, b)
  const changed = { affectsConfiguration: key => key === 'rattle.structuralDiagnostics' }
  h.edit(a, 'fn a() {}')
  h.settings.set(a.uri, false)
  h.events.get('ChangeConfiguration')(changed)
  assert.equal(h.timers.size, 0)
  assert.equal(h.markers.has(a.uri), false)
  assert.equal(h.markers.get(b.uri).length, 1)
  h.settings.set(a.uri, true)
  h.events.get('ChangeConfiguration')(changed)
  assert.deepEqual(h.markers.get(a.uri), [])
  h.edit(a, 'fn a(')
  h.dispose()
  assert.equal(h.timers.size, 0)
})

test('real providers share one snapshot, including signatures, definition and minimal edits', () => {
  const text = 'fn load(x: u32) -> (u32, bool)\r\nensures ok { result.0 ≡ x }\r\n{\r\n(x, true)\r\n}\r\nfn other() { load(2) }'
  const doc = document(text)
  const h = host(doc)
  const p = h.providers.get('CompletionItem')
  const fields = p.provideCompletionItems(doc, doc.positionAt(text.indexOf('.0') + 1), active)
  assert.deepEqual(Array.from(fields, field => field.label), ['0', '1'])
  const call = doc.positionAt(text.lastIndexOf('load') + 1)
  assert.equal(p.provideHover(doc, call, active).contents.literalText, 'fn load(x: u32) -> (u32, bool)')
  const target = p.provideDefinition(doc, call, active)
  assert.equal(target.uri, doc.uri)
  assert.deepEqual(target.range.start, {line: 0, character: 3})
  const symbols = p.provideDocumentSymbols(doc, active)
  assert.deepEqual(Array.from(symbols, x => x.name), ['load', 'other'])
  assert.deepEqual(symbols[0].selectionRange.start, target.range.start)
  assert.deepEqual(symbols[0].range.end, {line: 4, character: 1})
  const formatted = p.provideDocumentFormattingEdits(doc, { tabSize: 2, insertSpaces: true }, active)
  assert.deepEqual(Array.from(formatted, e => [e.range.start.line, e.newText]), [[1,'  '],[3,'  ']])
  assert.equal(doc.reads, 1)
  h.edit(doc, 'fn f() ensures { result eq } {}')
  const [eq] = p.provideCompletionItems(doc, doc.positionAt(doc.text.indexOf('eq }') + 2), active)
  assert.equal(eq.label, '≡')
  assert.equal(eq.filterText, 'eq')
  assert.equal(doc.reads, 2)
  h.settle()
  assert.equal(doc.reads, 2)
  h.dispose()
})

test('cancellation, large files and diagnostics-only opt-out are safe', () => {
  const doc = document('x'.repeat(MAX_LENGTH + 1))
  const h = host(doc)
  assert.equal(h.markers.get(doc.uri)[0].code, 'size-limit')
  assert.equal(doc.reads, 0)
  const p = h.providers.get('Hover')
  h.edit(doc, 'fn hello() {}')
  for (const fn of ['provideCompletionItems','provideHover','provideDefinition','provideDocumentFormattingEdits']) {
    assert.equal(p[fn](doc, {}, stopped), undefined)
  }
  assert.equal(p.provideDocumentSymbols(doc, stopped), undefined)
  assert.equal(doc.reads, 0)
  h.settings.set(doc.uri, false)
  h.settle()
  assert.equal(h.markers.has(doc.uri), false)
  assert.equal(p.provideDocumentSymbols(doc, active)[0].name, 'hello')
  h.dispose()
})

test('named clause symbols select labels and stay with their function', () => {
  const clause = 'ensures kept {\n  result ≡ x\n}'
  const text = [
    'fn first(x: u32) -> u32',
    '  requires ready { true }',
    '  /* ensures commented { false } */',
    '  ' + clause,
    '{ x }',
    'fn second(x: u32) -> u32',
    '  ensures kept { true }',
    '  ensures unfinished {',
  ].join('\n')
  const doc = document(text)
  const h = host(doc)
  const symbols = h.providers.get('DocumentSymbol').provideDocumentSymbols(doc, active)
  assert.deepEqual(Array.from(symbols, s => s.name), ['first', 'second'])
  assert.deepEqual(Array.from(symbols[0].children, s => s.name), ['ready', 'kept'])
  assert.deepEqual(Array.from(symbols[1].children, s => s.name), ['kept'])
  const [, named] = symbols[0].children
  const slice = r => text.slice(doc.offsetAt(r.start), doc.offsetAt(r.end))
  assert.equal(slice(named.range), clause)
  assert.equal(slice(named.selectionRange), 'kept')
  assert.equal(named.detail, 'ensures')
  assert.equal(slice(symbols[1].children[0].range), 'ensures kept { true }')
  assert.equal(doc.offsetAt(symbols[1].range.end), doc.offsetAt(symbols[1].children[0].range.end))
  h.dispose()
})
