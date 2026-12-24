'use strict'

// Offsets are UTF-16 code units, the same units as TextDocument.positionAt.
// Limit synchronous extension-host work even on minified or unfinished input.
const MAX_LENGTH = 512 * 1024
const MAX_TOKENS = 60000
const MAX_DEPTH = 128
const MAX_DIAGNOSTICS = 50
const closeFor = new Map([['(', ')'], ['[', ']'], ['{', '}'], ['⦃', '⦄'], ['⟦', '⟧']])
const closing = new Set(closeFor.values())

function scan(text) {
  if (text.length > MAX_LENGTH) return null
  const tokens = []
  const protectedRanges = []
  const problems = []
  const stack = []
  const word = /[_\p{ID_Start}][_\p{ID_Continue}]*/uy
  const raw = /(?:b|c)?r(#{0,255})"/y
  const quoted = /[bc]?"|b?'/y
  const lifetime = /'[_\p{ID_Start}][_\p{ID_Continue}]*/uy
  const operator = /::|->|=>|&&|\|\||==|!=|<=|>=/y
  let offset = 0

  function issue(code, start, end, message, replacement) {
    if (problems.length >= MAX_DIAGNOSTICS) return
    const problem = { code, start, end, message }
    if (replacement) problem.replacement = replacement
    problems.push(problem)
  }

  function at(regex) {
    regex.lastIndex = offset
    return regex.exec(text)
  }

  function add(start, value, kind = 'symbol') {
    const token = { index: tokens.length, start, end: offset, value, kind, parent: stack.at(-1), depth: stack.length }
    tokens.push(token)
    return token
  }

  while (offset < text.length) {
    if (tokens.length + protectedRanges.length >= MAX_TOKENS || stack.length > MAX_DEPTH) return null
    const start = offset
    const c = text[offset]
    if (/\s/.test(c)) {
      offset++
      continue
    }
    if (text.startsWith('//', offset)) {
      const end = text.indexOf('\n', offset + 2)
      offset = end < 0 ? text.length : end
      protectedRanges.push({ start, end: offset, includeEnd: true })
      continue
    }
    if (text.startsWith('/*', offset)) {
      offset += 2
      let depth = 1
      while (depth && offset < text.length) {
        if (text.startsWith('/*', offset)) {
          depth++
          offset += 2
        } else if (text.startsWith('*/', offset)) {
          depth--
          offset += 2
        } else offset++
      }
      if (depth) issue('unclosed-comment', start, start + 2, 'Close this block comment with */.')
      protectedRanges.push({ start, end: offset, includeEnd: depth > 0 })
      continue
    }

    // A lifetime or loop label such as 'a is distinct from a character 'a'.
    const name = c === "'" && at(lifetime)
    if (name && text[offset + name[0].length] !== "'") {
      offset += name[0].length
      add(start, name[0], 'lifetime')
      continue
    }
    const verbatim = at(raw)
    const opening = verbatim || at(quoted)
    if (opening) {
      const quote = opening[0].at(-1)
      offset += opening[0].length
      let closed = false
      if (verbatim) {
        const endMarker = '"' + verbatim[1]
        const end = text.indexOf(endMarker, offset)
        closed = end >= 0
        offset = closed ? end + endMarker.length : text.length
      } else {
        while (offset < text.length) {
          const next = text[offset++]
          if (next === quote) {
            closed = true
            break
          }
          if (next === '\\' && offset < text.length) offset++
          if (quote === "'" && next === '\n') break
        }
      }
      if (!closed) issue('unclosed-literal', start, start + opening[0].length,
        quote === "'" ? 'Close this character literal.' : 'Close this string literal.')
      protectedRanges.push({ start, end: offset, includeEnd: !closed })
      // Keep one opaque token so a literal in a clause counts as content.
      add(start, '', 'literal')
      continue
    }
    const ident = at(word)
    if (ident) {
      offset += ident[0].length
      add(start, ident[0], 'word')
      continue
    }
    const value = at(operator)?.[0] || c
    offset += value.length
    if (closing.has(value)) {
      const open = stack.pop()
      if (!open) {
        issue('unexpected-close', start, offset, 'No opening delimiter matches ' + value + '.')
      } else if (closeFor.get(open.value) !== value) {
        issue('mismatched-close', start, offset, 'Expected ' + closeFor.get(open.value) +
          ' to close ' + open.value + ', found ' + value + '.', closeFor.get(open.value))
      }
      const close = add(start, value)
      if (open) {
        open.close = close
        close.open = open
      }
    } else {
      const token = add(start, value)
      if (closeFor.has(value)) stack.push(token)
    }
  }
  for (const open of stack) {
    issue('unclosed-delimiter', open.start, open.end, 'Missing ' + closeFor.get(open.value) +
      ' for this ' + open.value + '.')
  }

  for (let i = 0; i < tokens.length; i++) {
    const token = tokens[i]
    const previous = tokens[i - 1]
    if (token.value === '[' && (previous?.value === '#' ||
      (previous?.value === '!' && tokens[i - 2]?.value === '#'))) token.attribute = true
    // Token trees and ghost blocks can contain declaration-shaped text.
    if (closeFor.has(token.value) && !token.attribute && (
      (previous?.value === '!' && tokens[i - 2]?.kind === 'word') ||
      previous?.value === 'ghost' ||
      (tokens[i - 2]?.value === '!' && tokens[i - 3]?.value === 'macro_rules')
    )) token.opaque = true
    if (token.parent?.opaque) token.opaque = true
    if (token.opaque) continue
    if (token.value !== 'requires' && token.value !== 'ensures') continue
    const brace = tokens[i + (tokens[i + 1]?.kind === 'word' ? 2 : 1)]
    if (brace?.value !== '{' || ['if', 'while', 'match', '::', '.'].includes(previous?.value)) continue
    token.clauseHead = true
    brace.clause = token.value
    if (brace.close && tokens[brace.index + 1] === brace.close) {
      issue('empty-clause', token.start, token.end, 'Add a condition inside this ' + token.value + ' clause.')
    }
  }
  return { text, tokens, protectedRanges, problems }
}

module.exports = { MAX_LENGTH, scan }
