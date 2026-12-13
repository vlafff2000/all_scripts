import assert from 'node:assert/strict'
import { createServer } from 'vite'

globalThis.HTMLAnchorElement = class {}
globalThis.document = { documentElement: { dataset: {}, style: { setProperty() {} } }, addEventListener() {} }
const server = await createServer({ server: { middlewareMode: true, hmr: false } })
try {
  const { isolines } = await server.ssrLoadModule('/src/model.ts')
  const points = [0, 1000].flatMap(x => [0, 1000].map(y => ({ x, y, v: x ? -660 : -680 })))
  const slice = pts => isolines(pts, 5, 3, 1.5, 110, -670)
  assert.equal(slice(points.map(p => ({ ...p, v: -670 }))).lines.length, 0)
  const fact = slice(points)
  assert.equal(fact.lines.length, 1)
  assert.equal(fact.lines[0].level, -670)
  assert.ok(Math.abs(fact.lines[0].at[0] - 500) < 1e-6)
  assert.equal(fact.lines[0].d.split('M').length, 2)
  const model = slice(points.map(p => ({ ...p, v: p.v + 2 })))
  assert.ok(model.lines[0].at[0] < fact.lines[0].at[0])
  assert.match(slice(points.map(p => ({ ...p, v: p.v + 30 }))).note, /обе стороны/)
  assert.equal(slice(points.slice(0, 2)).lines.length, 0)
  const pressure = isolines(points.map(p => ({ ...p, v: p.v + 720 })), 5, 5, 1.5)
  assert.deepEqual(pressure.lines.map(l => l.level), [45, 50, 55, 60])
  assert.ok(pressure.lines.every(l => !l.d.includes('NaN')))
} finally {
  await server.close()
}
