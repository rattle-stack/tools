'use strict'

// All services consume one snapshot of the active .rt document. No import
// resolution, compiler calls, project configuration or filesystem reads.
const { scan } = require('./scan')

const declarations = new Map([
  ['fn', 'Function'], ['struct', 'Struct'], ['enum', 'Enum'], ['trait', 'Interface'],
  ['mod', 'Module'], ['type', 'Class'], ['const', 'Constant'],
])
const keywords = [
  'fn', 'pub', 'let', 'mut', 'if', 'else', 'match', 'return', 'use', 'mod', 'struct',
  'impl', 'trait', 'enum', 'const', 'type', 'ghost', 'requires', 'ensures',
  'for', 'while', 'loop', 'break', 'continue', 'as', 'true', 'false',
]
const types = ['u8', 'u16', 'u32', 'u64', 'u128', 'usize', 'i8', 'i16', 'i32', 'i64',
  'i128', 'isize', 'bool', 'f32', 'f64']
const docs = new Map([
  ['total', 'Ask the checker to prove termination and absence of panics.'],
  ['never_panics', 'Require that the function cannot panic.'],
  ['partial', 'Opt out of the crate’s default totality requirement.'],
  ['requires', 'A precondition that callers must establish.'],
  ['ensures', 'A postcondition that the function must establish on return.'],
  ['result', 'The return value in a postcondition. Use result.0 for the first tuple field.'],
  ['ghost', 'Import or introduce specification names for contracts.'],
  ['fn', 'Declare a function. Try rtfn for a complete function snippet.'],
])
const logic = [
  ['≡', 'eq', 'Equality'], ['≤', 'le', 'Less than or equal'],
  ['→', 'implies', 'Implication'], ['×', 'and', 'Conjunction'],
]
const opening = new Set(['(', '{', '[', '⦃', '⟦'])

// Search a sorted list of half-open ranges in document coordinates.
function preceding(items, offset) {
  let lo = 0
  let hi = items.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (items[mid].start < offset) lo = mid + 1
    else hi = mid
  }
  return items[lo - 1]
}

function enclosing(token, property) {
  for (let t = token; t; t = t.parent) if (t[property]) return t
}

function hidden(model, offset) {
  const span = preceding(model.protectedRanges, offset)
  return span && (span.end > offset || (span.end === offset && span.includeEnd))
}

// Direct children only. Skip balanced nested parameter types, expressions and
// bodies in one step. Bound lookahead on incomplete declarations.
function * siblings(tokens, first) {
  const parent = tokens[first]?.parent
  for (let i = first, n = 0; n < 256 && tokens[i]?.parent === parent && tokens[i]; n++) {
    const token = tokens[i]
    yield token
    i = (token.close?.index ?? i) + 1
  }
}

function analyze(text) {
  const model = scan(text)
  if (!model) return null
  const { tokens } = model
  const symbols = []
  const names = []
  function bind(token, kind, detail, from, to) {
    if (token?.kind !== 'word' || token.value === '_' || token.value.length > 160) return
    names.push({ name: token.value, token, kind, detail, from, to })
  }
  for (const token of tokens) {
    const { index, value, parent } = token
    const next = tokens[index + 1]
    if (token.kind !== 'word' || token.opaque || enclosing(parent, 'clause') ||
        enclosing(parent, 'attribute')) continue

    const from = parent?.end ?? 0
    const to = parent?.close?.start ?? text.length
    const kind = declarations.get(value)
    if (kind && next?.kind === 'word' && next.value !== 'fn') {
      let end = next.end
      const children = []
      let detail = value + ' ' + next.value
      if (value === 'fn') {
        let params, resultTuple, body, signatureEnd
        const clauses = []
        for (const part of siblings(tokens, index + 2)) {
          if (part.value === 'fn') break
          if (part.value === '(' && !params) params = part
          else if (part.value === '(' && params?.close?.index === part.index - 2 &&
              tokens[part.index - 1]?.value === '->') resultTuple = part
          if (part.clauseHead) signatureEnd ??= part.start
          if (part.clause) {
            clauses.push(part)
            const label = tokens[part.index - 1]
            const head = tokens[part.index - 2]
            if (part.close?.value === '}' && label.kind === 'word' && head?.clauseHead) {
              children.push({ name: label.value, kind: 'Property', detail: part.clause,
                token: label, start: head.start, end: part.close.end })
            }
          }
          if ((part.value === '{' && !part.clause) || part.value === ';') {
            body = part
            signatureEnd ??= part.start
            break
          }
        }
        if (params && signatureEnd) {
          detail = text.slice(token.start, Math.min(signatureEnd, token.start + 180)).trim().replace(/\s+/g, ' ')
          end = body?.close?.end ?? body?.end ?? children.at(-1)?.end ?? next.end
          const scopeEnd = body?.close?.start ?? (body?.value === ';' ? body.start : to)
          const references = new Map()
          for (const arg of siblings(tokens, params.index + 1)) {
            if (arg.parent !== params) break
            if (tokens[arg.index + 1]?.value === ':' || arg.value === 'self') {
              bind(arg, 'Variable', 'Parameter of ' + next.value, params.close?.end ?? arg.end, scopeEnd)
              let ref = arg.index + 2
              if (arg.value === 'self') {
                ref = arg.index - 1
                if (tokens[ref]?.value === 'mut') ref--
                if (tokens[ref]?.kind === 'lifetime') ref--
              }
              if (tokens[ref]?.value === '&') {
                const pointee = ref + (tokens[ref + 1]?.kind === 'lifetime' ? 2 : 1)
                references.set(arg.value, tokens[pointee]?.value === 'mut' ? 'mutable' : 'shared')
              }
            }
          }
          for (const clause of clauses) clause.references = references
        }
        if (resultTuple?.close) {
          let fields = 0, generic = 0
          for (const field of siblings(tokens, resultTuple.index + 1)) {
            if (field.parent !== resultTuple) break
            if (field.value === '<') generic++
            if (field.value === '>' && generic) generic--
            if (field.value === ',' && !generic) fields++
          }
          if (fields && tokens[resultTuple.close.index - 1]?.value !== ',') fields++
          for (const clause of clauses) if (clause.clause === 'ensures') clause.fields = fields
        }
      }
      bind(next, kind, detail, from, to)
      symbols.push({ name: next.value, kind, detail, token: next, start: token.start, end, children })
    }
    if (value === 'let') {
      const pattern = next?.value === 'mut' ? tokens[index + 2] : next
      const bindings = []
      if (pattern?.value === '(') {
        for (const entry of siblings(tokens, pattern.index + 1)) {
          if (entry.parent !== pattern) break
          if (entry.value !== 'mut') bindings.push(entry)
        }
      } else if (pattern && ['=', ':', ';'].includes(tokens[pattern.index + 1]?.value)) bindings.push(pattern)
      for (const part of siblings(tokens, index + 1)) {
        if (part.value === 'let') break
        if (part.value !== ';') continue
        for (const name of bindings) bind(name, 'Variable', 'Local binding', part.end, to)
        break
      }
    }
    if (value === 'use') {
      for (const part of siblings(tokens, index + 1)) {
        if (part.value === ';') break
        const imports = part.value === '{' ? siblings(tokens, part.index + 1) : [part]
        for (const name of imports) {
          if (part.value === '{' && name.parent !== part) break
          if ([',', '}', ';'].includes(tokens[name.index + 1]?.value)) {
            bind(name, 'Reference', 'Imported name', from, to)
          }
        }
      }
    }
  }
  return { ...model, names, symbols }
}

function completions(model, offset) {
  if (!model || hidden(model, offset)) return []
  const word = preceding(model.tokens, offset)
  const editing = word?.kind === 'word' && word.end >= offset
  const before = editing ? model.tokens[word.index - 1] : word
  const parent = opening.has(before?.value) ? before : before?.parent
  if (enclosing(parent, 'opaque')) return []
  const clause = enclosing(parent, 'clause')
  const prefix = editing ? model.text.slice(word.start, offset).toLowerCase() : ''
  const result = new Map()
  function add(label, kind, detail, alias) {
    if (prefix && !label.toLowerCase().startsWith(prefix) && !alias?.startsWith(prefix)) return
    result.set(label, { label, kind, detail: detail || docs.get(label), alias })
  }
  if (before?.value === '.') {
    const name = model.tokens[before.index - 1]?.value
    const reference = clause?.references?.get(name)
    if (clause?.fields && name === 'result') {
      for (let n = 0; n < clause.fields; n++) add(String(n), 'Field', 'Return tuple field')
    } else if (reference === 'shared') {
      add('now', 'Field', 'Value behind this shared reference')
    } else if (reference === 'mutable') {
      add('old', 'Field', 'Value before the call')
      if (clause.clause === 'ensures') add('new', 'Field', 'Value when the borrow ends')
    }
  } else if (before?.value === '::') {
    const type = model.tokens[before.index - 1]?.value
    if (types.includes(type) && !['f32', 'f64', 'bool'].includes(type)) {
      for (const bound of ['MIN', 'MAX']) add(bound, 'Constant', 'Limit of ' + type)
    }
  } else if (enclosing(parent, 'attribute')) {
    for (const key of ['total', 'never_panics', 'partial']) add(key, 'Keyword')
  } else if (!clause && [':', '->', 'as'].includes(before?.value)) {
    for (const type of types) add(type, 'TypeParameter', 'Primitive type')
    for (const entry of model.names) {
      if (entry.from <= offset && offset <= entry.to && ['Class', 'Enum', 'Struct'].includes(entry.kind)) {
        add(entry.name, entry.kind, entry.detail)
      }
    }
  } else {
    if (clause) {
      if (clause.clause === 'ensures') add('result', 'Variable')
      for (const [symbol, alias, detail] of logic) add(symbol, 'Operator', detail, alias)
      for (const value of ['true', 'false']) add(value, 'Keyword')
    } else {
      for (const value of keywords) add(value, 'Keyword')
      for (const type of types) add(type, 'TypeParameter', 'Primitive type')
    }
    for (const entry of model.names) {
      if (entry.from <= offset && offset <= entry.to) add(entry.name, entry.kind, entry.detail)
    }
  }
  return Array.from(result.values()).slice(0, 200)
}

function identify(model, offset) {
  if (!model || hidden(model, offset)) return
  const token = preceding(model.tokens, offset + 1)
  if (token?.kind !== 'word' || token.end < offset || enclosing(token.parent, 'opaque')) return
  if (['.', '::'].includes(model.tokens[token.index - 1]?.value)) return
  const matches = model.names.filter(n => n.name === token.value && n.from <= offset && offset <= n.to)
  const own = model.names.find(n => n.token === token)
  const best = matches.sort((a, b) => b.from - a.from)
  // A shared name for multiple declarations is ambiguous without type checking.
  const local = own ?? (best[0]?.from === best[1]?.from ? undefined : best[0])
  if (!local && token.value === 'result' && enclosing(token.parent, 'clause')?.clause !== 'ensures') return
  const detail = local?.detail ?? docs.get(token.value)
  if (detail) return { token, detail, definition: local?.kind === 'Reference' ? undefined : local?.token }
}

const continuation = new Set(['+', '-', '*', '/', '%', '&', '|', '^', '&&', '||', '→', '×', '≡',
  '=', '::', '.', '->', '=>', '==', '!=', '≤', '≥', 'where'])

// Return only edits of a line's leading indentation. Deliberately leave all
// other bytes, including LF/CRLF and blank lines, to VS Code and the author.
function indentation(model, options) {
  if (!model || model.problems.length) return []
  const { text, tokens } = model
  const width = Math.max(1, Math.min(16, Math.floor(options.tabSize) || 4))
  const unit = options.insertSpaces ? ' '.repeat(width) : '\t'
  const edits = []
  let index = 0
  for (let start = 0; start < text.length;) {
    const lf = text.indexOf('\n', start)
    const end = lf === -1 ? text.length : lf
    while (tokens[index] && tokens[index].start < start) index++
    const first = tokens[index]
    if (!first) break
    if (first.start < end && /^[ \t]*$/.test(text.slice(start, first.start)) &&
        !enclosing(first.parent, 'opaque') && !first.open?.opaque &&
        !continuation.has(first.value) && !continuation.has(tokens[index - 1]?.value)) {
      const contract = first.clauseHead || first.clause || first.open?.clause || enclosing(first.parent, 'clause')
      const depth = first.depth + (contract ? 1 : 0)
      const replacement = unit.repeat(depth)
      const alignedTerm = contract && first.value === '(' && tokens[index - 1]?.value === ')'
      if (!alignedTerm && text.slice(start, first.start) !== replacement) {
        edits.push({ start, end: first.start, replacement })
        if (edits.length > 5000) return []
      }
    }
    start = end + 1
  }
  return edits
}

module.exports = { analyze, completions, identify, indentation }
