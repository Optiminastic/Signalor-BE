// Runs the tracker script against a minimal fake browser and checks what it sends.
// Run: node --test apps/signals/tests/js/signalor.test.mjs (also run by test_script_js.py).
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const SOURCE = readFileSync(new URL('../../static/signals/signalor.js', import.meta.url), 'utf8')

function browser({ dnt = '0', gpc = false, site = 'abcd1234', href = 'https://brand.co.uk/', referrer = 'https://chatgpt.com/', dataLayer } = {}) {
  const sent = []
  const listeners = {}
  const on = (name, fn) => (listeners[name] = fn)
  const location = { href }
  const document = {
    referrer,
    visibilityState: 'visible',
    documentElement: { scrollHeight: 2000, scrollTop: 0 },
    currentScript: { src: 'https://api.signalor.ai/api/signals/s.js', getAttribute: () => site },
    addEventListener: on,
  }
  const window = {
    location,
    innerWidth: 1280,
    innerHeight: 800,
    scrollY: 0,
    crypto: { randomUUID: () => crypto.randomUUID() },
    history: { pushState: (_s, _t, url) => (location.href = url) },
    addEventListener: on,
    dataLayer,
  }
  const navigator = {
    doNotTrack: dnt,
    globalPrivacyControl: gpc,
    sendBeacon: (url, body) => (sent.push({ url, ...JSON.parse(body) }), true),
  }
  vm.runInNewContext(SOURCE, { window, document, navigator, URL, JSON, Math, Date })
  return { sent, listeners, window, document }
}

const conversions = sent => sent.flatMap(b => b.events).filter(e => e.type === 'conversion')

test('a page load sends one pageview with the site key and outside referrer', () => {
  const { sent } = browser()
  assert.equal(sent.length, 1)
  assert.equal(sent[0].url, 'https://api.signalor.ai/api/signals/collect/')
  assert.equal(sent[0].site, 'abcd1234')
  const [event] = sent[0].events
  assert.deepEqual([event.type, event.url, event.referrer, event.w], ['pageview', 'https://brand.co.uk/', 'https://chatgpt.com/', 1280])
})

test('do not track, global privacy control or a missing key send nothing', () => {
  assert.equal(browser({ dnt: '1' }).sent.length, 0)
  assert.equal(browser({ gpc: true }).sent.length, 0)
  assert.equal(browser({ site: null }).sent.length, 0)
})

test('a route change measures the old page and counts the new one without the referrer', () => {
  const { sent, window } = browser()
  const firstId = sent[0].events[0].id
  window.history.pushState({}, '', 'https://brand.co.uk/pricing')
  const [engage, next] = [sent[1].events[0], sent[2].events[0]]
  assert.deepEqual([engage.type, engage.pv], ['engage', firstId])
  assert.deepEqual([next.type, next.url, next.referrer], ['pageview', 'https://brand.co.uk/pricing', ''])
})

test('hiding the page sends engagement with the deepest scroll', () => {
  const { sent, listeners, window, document } = browser()
  window.scrollY = 600
  listeners.scroll()
  document.visibilityState = 'hidden'
  listeners.visibilitychange()
  const engage = sent.at(-1).events[0]
  assert.equal(engage.type, 'engage')
  assert.equal(engage.scroll, 50)
  assert.ok(engage.seconds >= 0)
})

test('a purchase already in the dataLayer is sent, tied to the pageview', () => {
  const dataLayer = [{ event: 'purchase', ecommerce: { transaction_id: 'T-1042', value: 49.99, currency: 'GBP' } }]
  const { sent } = browser({ dataLayer })
  const [c] = conversions(sent)
  assert.deepEqual([c.name, c.value, c.currency, c.order], ['purchase', 49.99, 'GBP', 'T-1042'])
  assert.equal(c.pv, sent[0].events[0].id)
})

test('later pushes and the gtag format are caught; other events are ignored', () => {
  const { sent, window } = browser({ dataLayer: [] })
  window.dataLayer.push({ event: 'add_to_cart', ecommerce: { value: '19.50', currency: 'gbp' } })
  window.dataLayer.push(['event', 'begin_checkout', { value: 69, currency: 'GBP' }])
  window.dataLayer.push({ event: 'page_view' }, { ecommerce: null })
  assert.deepEqual(conversions(sent).map(c => [c.name, c.value]), [['cart', 19.5], ['checkout', 69]])
})

test('signalor.track works without GA4, and bad values are cleaned instead of breaking the batch', () => {
  const { sent, window } = browser()
  window.signalor.track('purchase', { value: 'abc', currency: 'pounds', order_id: 'x'.repeat(100) })
  window.signalor.track('refund', { value: 5 })
  const [c] = conversions(sent)
  assert.deepEqual([c.name, c.value, c.currency, c.order.length], ['purchase', 0, '', 64])
  assert.equal(conversions(sent).length, 1)
})

test('nothing is sent under do not track, conversions included', () => {
  const { sent } = browser({ dnt: '1', dataLayer: [{ event: 'purchase', ecommerce: { value: 10 } }] })
  assert.equal(sent.length, 0)
})
