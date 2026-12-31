'use strict'

const { constants } = require('node:fs')
const fs = require('node:fs/promises')
const path = require('node:path')
const { analyze } = require('./language')
const { MAX_LENGTH } = require('./scan')

const MAX_LOG_BYTES = 2 * 1024 * 1024
const MAX_GOALS = 1000
const MAX_SOURCE_BYTES = MAX_LENGTH * 4
const MAX_TOTAL_SOURCE_BYTES = MAX_SOURCE_BYTES * 8
const MAX_SOURCE_FILES = 128
const importSource = 'RattleStack (saved build log, unverified)'

function parseBuildLog(text) {
  const goals = []
  let functionName, location, sawGoal = false
  for (const [index, raw] of text.split(/\r\n|\r|\n/).entries()) {
    const line = raw.replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, '')
    const header = /^error: `([^`]+)` has goals that (?:its tactic doesn't prove|proofs\/ doesn't answer)/.exec(line)
    if (header) {
      functionName = header[1]
      location = undefined
      sawGoal = false
    } else if (/^(?:found \d+ errors?|ERROR:|INFO:|error:|\s+if a goal is false)/.test(line)) {
      functionName = location = undefined
    } else if (functionName) {
      const loc = /^\s*-->\s+(.+\.rt):(\d+):(\d+)\s*$/.exec(line)
      if (loc && !location && !sawGoal && loc.slice(2).every(value => Number.isSafeInteger(Number(value)) && Number(value) > 0)) {
        location = { path: loc[1], declaration: Number(loc[2]), column: Number(loc[3]) }
      }
      const goal = /^\s+goal ([^\s,]+), line (\d+)\s*:/.exec(line)
      if (goal) {
        sawGoal = true
        if (!Number.isSafeInteger(Number(goal[2])) || Number(goal[2]) < 1) continue
        if (goals.length >= MAX_GOALS) throw new Error('Too many goals in the selected build log.')
        // Only the header is needed. A wrapped statement or solver comment is
        // not a new goal and cannot change the source location.
        goals.push({ function: functionName, ...location, name: goal[1], line: Number(goal[2]),
          logRange: { start: { line: index, character: 0 }, end: { line: index, character: raw.length } } })
      }
    }
  }
  return goals
}

function pointAt(text, offset) {
  const lines = text.slice(0, offset).split(/\r\n|\r|\n/)
  return { line: lines.length - 1, character: lines.at(-1).length }
}

function clauseIndex(text) {
  const model = analyze(text)
  if (!model) return []
  return model.symbols.filter(symbol => symbol.kind === 'Function').map(symbol => ({
    name: symbol.name, start: symbol.start,
    children: symbol.children.map(child => ({
      name: child.name, detail: child.detail, start: child.token.start, end: child.token.end,
    })),
  }))
}

function matchClause(goal, text, index = clauseIndex(text)) {
  // The compiler joins a function's modules and its name with `-`, which no name in Rattle contains.
  const name = goal.function.slice(goal.function.lastIndexOf('-') + 1)
  let functions = index.filter(symbol => symbol.name === name)
  if (functions.length > 1) {
    // A repeated name may belong to another module in the same file.
    functions = functions.filter(symbol => pointAt(text, symbol.start).line + 1 === goal.declaration)
  }
  if (functions.length !== 1) return
  // `returns-clause-LABEL` for the last expression, `returns-then-CONDITION-clause-LABEL` for an earlier return.
  const returns = /^returns-(?:.+-)?clause-([^-]+)$/.exec(goal.name)
  const label = returns ? returns[1] : goal.name
  const clauses = functions[0].children.filter(child => child.name === label && (!returns || child.detail === 'ensures'))
  if (clauses.length === 1) return clauses[0]
}

// The log is untrusted text. Never resolve a path outside the explicitly chosen
// local source root, including a symlink that points beyond that root.
function inside(root, file) {
  const relative = path.relative(root, file)
  return relative !== '' && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}

async function readText(file, maxBytes) {
  // Look only at the file that is open, since its path could lead elsewhere by then. Without
  // O_NONBLOCK, which Windows does not have, opening a pipe would wait for a writer.
  const handle = await fs.open(file, constants.O_RDONLY | (constants.O_NONBLOCK ?? 0))
  try {
    const stat = await handle.stat()
    if (!stat.isFile() || stat.size > maxBytes) throw new Error('File is not regular or exceeds the size limit.')
    const buffer = Buffer.alloc(maxBytes + 1)
    let count = 0
    while (count < buffer.length) {
      const { bytesRead } = await handle.read(buffer, count, buffer.length - count, null)
      if (!bytesRead) break
      count += bytesRead
    }
    if (count > maxBytes) throw new Error('File exceeds the size limit.')
    return new TextDecoder('utf-8', { fatal: true }).decode(buffer.subarray(0, count))
  } finally {
    await handle.close()
  }
}

async function loadSource(root, reported, maxBytes) {
  if (!reported || /[\x00-\x1f]/.test(reported)) return
  // Do not reinterpret a foreign absolute Windows path as a local relative path.
  if (path.win32.isAbsolute(reported) && !path.isAbsolute(reported)) return
  const candidate = path.resolve(root, reported.replace(/\\/g, path.sep))
  if (!inside(root, candidate)) return
  try {
    const file = await fs.realpath(candidate)
    if (!inside(root, file) || path.extname(file) !== '.rt') return
    const text = await readText(file, maxBytes)
    return { file, text, index: clauseIndex(text) }
  } catch {
    // Generated, missing, or unreadable sources remain represented on the log.
    return
  }
}

async function importBuildLog(log, sourceRoot) {
  const root = await fs.realpath(sourceRoot)
  const text = await readText(log, MAX_LOG_BYTES)
  const goals = parseBuildLog(text)
  const sources = new Map()
  const diagnostics = []
  let remaining = MAX_TOTAL_SOURCE_BYTES
  for (const goal of goals) {
    if (!sources.has(goal.path)) {
      const source = sources.size < MAX_SOURCE_FILES && remaining > 0
        ? await loadSource(root, goal.path, Math.min(MAX_SOURCE_BYTES, remaining)) : undefined
      if (source) remaining -= Buffer.byteLength(source.text)
      sources.set(goal.path, source)
    }
    const source = sources.get(goal.path)
    const span = source && matchClause(goal, source.text, source.index)
    const location = goal.path ? goal.path + ':' + goal.line + ' (declaration ' + goal.declaration + ':' + goal.column + ')' :
      'unknown source path, line ' + goal.line
    const message = 'Open goal ' + goal.name + ' in ' + goal.function + ' — ' +
      (span ? 'unverified source match' : 'unverified: no unique clause match') + '. Reported at ' + location + '.'
    diagnostics.push({
      file: span ? source.file : log, message, logRange: goal.logRange,
      range: span ? { start: pointAt(source.text, span.start), end: pointAt(source.text, span.end) } : goal.logRange,
    })
  }
  return { diagnostics }
}

function registerBuildLogCommands(vscode, context) {
  const { commands, languages, window, workspace } = vscode
  const collection = languages.createDiagnosticCollection('rattlestack-build-log')
  let generation = 0
  const asRange = ({ start, end }) => new vscode.Range(start.line, start.character, end.line, end.character)

  async function importLog() {
    const current = ++generation
    const pickedLog = await window.showOpenDialog({ canSelectFiles: true, canSelectFolders: false,
      canSelectMany: false, openLabel: 'Import saved Rattle build log' })
    if (!pickedLog || current !== generation) return
    const log = pickedLog[0]
    if (log.scheme !== 'file') {
      window.showErrorMessage('Choose a local file for the saved Rattle build log.')
      return
    }
    const pickedRoot = await window.showOpenDialog({ canSelectFiles: false, canSelectFolders: true,
      canSelectMany: false, openLabel: 'Resolve source paths from this folder',
      defaultUri: workspace.getWorkspaceFolder(log)?.uri })
    if (!pickedRoot || current !== generation) return
    const root = pickedRoot[0]
    if (root.scheme !== 'file') {
      window.showErrorMessage('Choose a local folder for the Rattle source files.')
      return
    }
    try {
      const { diagnostics } = await importBuildLog(log.fsPath, root.fsPath)
      if (current !== generation) return
      const files = new Map()
      for (const item of diagnostics) {
        const diagnostic = new vscode.Diagnostic(asRange(item.range), item.message, vscode.DiagnosticSeverity.Warning)
        diagnostic.source = importSource
        // The saved log remains the evidence, even when the source still has
        // the same function and label; the compiler did not supply a digest.
        diagnostic.relatedInformation = [new vscode.DiagnosticRelatedInformation(
          new vscode.Location(log, asRange(item.logRange)), 'Original saved build log')]
        if (!files.has(item.file)) files.set(item.file, [])
        files.get(item.file).push(diagnostic)
      }
      collection.clear()
      for (const [file, entries] of files) collection.set(vscode.Uri.file(file), entries)
      window.showInformationMessage(diagnostics.length
        ? 'Imported ' + diagnostics.length + ' unverified goal(s). See Problems.'
        : 'No recognized open goals. Check the build exit status separately.')
    } catch (error) {
      if (current === generation) window.showErrorMessage('Could not import build log: ' + error.message)
    }
  }

  context.subscriptions.push(collection,
    commands.registerCommand('rattle.importBuildLog', importLog),
    commands.registerCommand('rattle.clearBuildLog', () => { generation++; collection.clear() }),
    { dispose() { generation++ } })
}

module.exports = { parseBuildLog, matchClause, importBuildLog, registerBuildLogCommands }
