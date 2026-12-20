export function capacity(total, unit, remaining, current, waiting) {
  if (!(unit > 0)) return null
  const reserved = current ? Math.max(0, remaining) : 0
  const free = Math.max(0, total - reserved)
  const slots = Math.floor(free / unit)
  return {
    slots, extra: Math.max(0, slots - waiting),
    overflow: Math.max(0, waiting - slots),
    short: Math.max(0, reserved + waiting * unit - total)
  }
}

export function tokens(value) {
  return String(value).toLowerCase().split(/[\s,，、;；]+/).filter(Boolean)
}

export function resolveNames(input, candidates) {
  const result = []
  for (const token of tokens(input)) {
    const exact = candidates.filter(r => r.terms.includes(token))
    const matches = exact.length ? exact : candidates.filter(r => r.terms.some(t => t.includes(token)))
    if (matches.length !== 1) return { error: '“' + token + '”' + (matches.length ? '有多项匹配，请点选' : '没有匹配项') }
    result.push(matches[0])
  }
  return { result }
}
