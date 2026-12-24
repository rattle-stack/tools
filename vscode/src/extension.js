'use strict'

const vscode = require('vscode')
const { analyze, completions, identify, indentation } = require('./language')
const { MAX_LENGTH, scan } = require('./scan')

const selector = { language: 'rattle' }
const source = 'RattleStack (structure only)'
const delimiterIssues = new Set(['mismatched-close', 'unexpected-close', 'unclosed-delimiter'])

function range(doc, span) {
  return new vscode.Range(doc.positionAt(span.start), doc.positionAt(span.end))
}

function documentSymbol(doc, symbol) {
  const item = new vscode.DocumentSymbol(
    symbol.name, symbol.detail, vscode.SymbolKind[symbol.kind], range(doc, symbol), range(doc, symbol.token)
  )
  if (symbol.children?.length) item.children = symbol.children.map(child => documentSymbol(doc, child))
  return item
}

function activate(context) {
  const { languages, workspace } = vscode
  const diagnostics = languages.createDiagnosticCollection('rattlestack-structure')
  const cache = new WeakMap()
  const pending = new Map()
  const reportedVersion = new WeakMap()

  function snapshot(doc) {
    if (doc.isClosed || doc.languageId !== selector.language) return null
    const last = cache.get(doc)
    if (last?.version === doc.version) return last.model
    const end = doc.lineAt(doc.lineCount - 1).range.end
    const model = doc.offsetAt(end) > MAX_LENGTH ? null : analyze(doc.getText())
    cache.set(doc, { version: doc.version, model })
    return model
  }

  function cancel(doc) {
    clearTimeout(pending.get(doc))
    pending.delete(doc)
  }

  function refresh(doc, typing = false) {
    if (doc.languageId !== selector.language) return
    cancel(doc)
    if (doc.isClosed || !workspace.getConfiguration('rattle', doc.uri).get('structuralDiagnostics', true)) {
      reportedVersion.delete(doc)
      diagnostics.delete(doc.uri)
      return
    }
    if (typing) {
      pending.set(doc, setTimeout(() => refresh(doc), 180))
      return
    }
    const model = snapshot(doc)
    const issues = model?.problems ?? [{
      code: 'size-limit', start: 0, end: 0,
      message: 'Skipped editor checks for a large or deeply nested document.',
    }]
    reportedVersion.set(doc, doc.version)
    diagnostics.set(doc.uri, issues.map(issue => {
      const severity = issue.code === 'size-limit' ? vscode.DiagnosticSeverity.Information :
        issue.code === 'empty-clause' ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Error
      const diagnostic = new vscode.Diagnostic(range(doc, issue), issue.message, severity)
      diagnostic.code = issue.code
      diagnostic.source = source
      return diagnostic
    }))
  }

  const providers = {
    provideCompletionItems(doc, position, token) {
      if (token.isCancellationRequested) return
      return completions(snapshot(doc), doc.offsetAt(position)).map(item => {
        const suggestion = new vscode.CompletionItem(item.label, vscode.CompletionItemKind[item.kind])
        suggestion.detail = item.detail
        if (item.alias) suggestion.filterText = item.alias
        return suggestion
      })
    },
    provideHover(doc, position, token) {
      if (token.isCancellationRequested) return
      const match = identify(snapshot(doc), doc.offsetAt(position))
      if (match) {
        // Keep source-derived signatures literal, even if they resemble Markdown.
        return new vscode.Hover(new vscode.MarkdownString().appendText(match.detail), range(doc, match.token))
      }
    },
    provideDefinition(doc, position, token) {
      if (token.isCancellationRequested) return
      const target = identify(snapshot(doc), doc.offsetAt(position))?.definition
      if (target) return new vscode.Location(doc.uri, range(doc, target))
    },
    provideDocumentSymbols(doc, token) {
      if (token.isCancellationRequested) return
      return (snapshot(doc)?.symbols ?? []).map(symbol => documentSymbol(doc, symbol))
    },
    provideCodeActions(doc, _range, context, token) {
      if (token.isCancellationRequested || reportedVersion.get(doc) !== doc.version) return
      const model = snapshot(doc)
      if (!model) return
      const errors = model.problems.filter(problem => delimiterIssues.has(problem.code))
      if (errors.length !== 1 || errors[0].code !== 'mismatched-close') return
      const { start, end, replacement } = errors[0]
      const diagnostic = context.diagnostics.find(d => d.source === source && d.code === 'mismatched-close' &&
        d.message === errors[0].message && doc.offsetAt(d.range.start) === start && doc.offsetAt(d.range.end) === end)
      if (!diagnostic) return

      const fixed = scan(model.text.slice(0, start) + replacement + model.text.slice(end))
      if (!fixed || fixed.problems.some(problem => delimiterIssues.has(problem.code))) return
      const action = new vscode.CodeAction('Replace with ' + replacement, vscode.CodeActionKind.QuickFix)
      action.diagnostics = [diagnostic]
      action.edit = new vscode.WorkspaceEdit()
      action.edit.replace(doc.uri, range(doc, { start, end }), replacement)
      return [action]
    },
    provideDocumentFormattingEdits(doc, options, token) {
      if (token.isCancellationRequested) return
      return indentation(snapshot(doc), options).map(edit =>
        vscode.TextEdit.replace(range(doc, edit), edit.replacement))
    },
  }

  context.subscriptions.push(
    diagnostics,
    languages.registerCompletionItemProvider(selector, providers, '[', '.', ':'),
    languages.registerHoverProvider(selector, providers),
    languages.registerDefinitionProvider(selector, providers),
    languages.registerDocumentSymbolProvider(selector, providers),
    languages.registerDocumentFormattingEditProvider(selector, providers),
    languages.registerCodeActionsProvider(selector, providers, {
      providedCodeActionKinds: [vscode.CodeActionKind.QuickFix],
    }),
    workspace.onDidOpenTextDocument(doc => refresh(doc)),
    workspace.onDidChangeTextDocument(event => refresh(event.document, true)),
    workspace.onDidCloseTextDocument(doc => {
      cancel(doc)
      cache.delete(doc)
      reportedVersion.delete(doc)
      if (doc.languageId === selector.language) diagnostics.delete(doc.uri)
    }),
    workspace.onDidChangeConfiguration(event => {
      if (event.affectsConfiguration('rattle.structuralDiagnostics')) {
        for (const doc of workspace.textDocuments) refresh(doc)
      }
    }),
    { dispose() { for (const doc of pending.keys()) cancel(doc) } },
  )
  for (const doc of workspace.textDocuments) refresh(doc)
}

module.exports = { activate }
