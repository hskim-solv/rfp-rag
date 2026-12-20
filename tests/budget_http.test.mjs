// Run through python -m scripts.budget_http_check. No external endpoint is accepted.
import assert from 'node:assert/strict'
import test from 'node:test'

const { BUDGET_FULL, BUDGET_LIMITED, BUDGET_EDGE } = process.env
assert.ok(Number(process.versions.node.split('.')[0]) >= 22, 'Requires Node.js 22+')
const question = '사업 예산은 얼마인가요?'

function post(port, docId, id, extra = {}) {
  assert.match(port, /^[1-9]\d{0,4}$/)
  return fetch(`http://127.0.0.1:${port}/v1/budget`, {
    method: 'POST',
    redirect: 'error',
    signal: AbortSignal.timeout(5000),
    headers: { 'Content-Type': 'application/json', 'X-Request-ID': id },
    body: JSON.stringify({ doc_id: docId, question, ...extra }),
  })
}

// Inspect the original integer token. Number has already rounded some values.
function readExact(text) {
  return JSON.parse(text, (key, value, context) => {
    if (key !== 'amount_krw' || value === null) return value
    assert.equal(typeof value, 'number')
    assert.match(context.source, /^[1-9]\d{0,23}$/)
    return BigInt(context.source)
  })
}

async function responseFor(port, docId) {
  const id = 'read-' + docId
  const response = await post(port, docId, id)
  assert.equal(response.status, 200)
  assert.equal(response.headers.get('X-Request-ID'), id)
  assert.equal(response.headers.get('Cache-Control'), 'no-store')
  const wire = await response.text()
  const body = readExact(wire)
  assert.equal(body.request_id, id)
  assert.ok(body.retrieved.length > 0)
  assert.ok(body.retrieved.every(k => k.startsWith(docId + '-')))
  return { wire, body }
}

function expectHold(body, status) {
  assert.equal(body.status, status)
  assert.equal(body.amount_krw, null)
  assert.equal(body.answer, null)
  assert.deepEqual(body.sources, [])
}

test('lake · confirmed amount, registration and retrieved line', async () => {
  const { body, wire } = await responseFor(BUDGET_FULL, 'lake')
  assert.equal(body.status, 'supported')
  assert.equal(body.amount_krw, 512000n)
  assert.equal(JSON.parse(wire).amount_krw, 512000)
  assert.equal(body.answer, '사업 예산은 512,000원입니다.')
  assert.deepEqual(body.retrieved.sort(), ['lake-1', 'lake-2'])
  assert.deepEqual(body.sources.sort(), [
    'lake-1#line3', 'lake-1#registration', 'lake-2#registration',
  ])
})

for (const [docId, status, count, port] of [
  ['hill', 'conflict', 2, BUDGET_FULL],
  ['rain', 'missing', 1, BUDGET_FULL],
  ['wind', 'unresolved', 2, BUDGET_FULL],
  ['tower', 'incomplete', 1, BUDGET_LIMITED],
]) {
  test(`${docId} · hold ${status}`, async () => {
    const { body } = await responseFor(port, docId)
    assert.equal(body.retrieved.length, count)
    assert.equal(new Set(body.retrieved).size, count)
    expectHold(body, status)
  })
}

test('reject an extra field', async () => {
  const result = await post(BUDGET_FULL, 'lake', 'field-check', { expected_amount: 123 })
  assert.equal(result.status, 422)
  await result.body.cancel()
})

test('reject an invalid request ID', async () => {
  const result = await post(BUDGET_FULL, 'lake', 'invalid id')
  assert.equal(result.status, 422)
  await result.body.cancel()
})

for (const [i, exact] of [9007199254740991n, 9007199254740992n, 9007199254740993n].entries()) {
  test(`integer ${exact} · preserve the token and check ordinary parsing`, async t => {
    const { body, wire } = await responseFor(BUDGET_EDGE, 'num' + i)
    assert.equal(body.status, 'supported')
    assert.equal(body.amount_krw, exact)
    assert.equal(body.answer, `사업 예산은 ${exact.toLocaleString('en-US')}원입니다.`)
    const value = JSON.parse(wire).amount_krw
    t.diagnostic(`wire=${body.amount_krw} Number=${value} safe=${Number.isSafeInteger(value)}`)
    assert.equal(Number.isSafeInteger(value), i === 0)
    assert.equal(BigInt(value) === exact, i !== 2)
  })
}

test('the hold check catches wrong decisions and leaked fields', () => {
  const clean = { status: 'missing', amount_krw: null, answer: null, sources: [] }
  expectHold(clean, 'missing')
  for (const change of [{ status: 'supported' }, { amount_krw: 0 }, { answer: '1원' }, { sources: ['x'] }]) {
    assert.throws(() => expectHold({ ...clean, ...change }, 'missing'), assert.AssertionError)
  }
})

test('do not turn a string, fraction, exponent or oversized integer into a valid field', () => {
  for (const token of ['"123"', '1.2', '1e3', '9'.repeat(25)]) {
    assert.throws(() => readExact(`{"amount_krw":${token}}`), assert.AssertionError)
  }
})
