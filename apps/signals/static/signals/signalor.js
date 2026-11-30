/*!
 * signalor.ai tracker - counts visits to this site without cookies or personal data.
 * Install: <script defer src="https://<api>/api/signals/s.js" data-site="KEY"></script>
 * Sends nothing when Do Not Track or Global Privacy Control is on.
 */
;(function (w, d, n) {
  'use strict'
  var script = d.currentScript
  var site = script && script.getAttribute('data-site')
  if (!site) return
  if (n.doNotTrack === '1' || w.doNotTrack === '1' || n.globalPrivacyControl === true) return

  var endpoint = new URL('/api/signals/collect/', script.src).href
  var page = null // { id, shownMs, visibleSince, scroll }
  var lastUrl = ''
  var firstReferrer = d.referrer

  function uuid() {
    if (w.crypto && w.crypto.randomUUID) return w.crypto.randomUUID()
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
      var r = (Math.random() * 16) | 0
      return (c === 'x' ? r : (r & 3) | 8).toString(16)
    })
  }

  function send(events) {
    var body = JSON.stringify({ site: site, events: events })
    // sendBeacon posts text/plain: no CORS preflight, and it survives the page closing.
    if (n.sendBeacon && n.sendBeacon(endpoint, body)) return
    if (w.fetch) {
      w.fetch(endpoint, { method: 'POST', body: body, keepalive: true, mode: 'no-cors', headers: { 'Content-Type': 'text/plain' } }).catch(function () {})
    }
  }

  function seconds() {
    var ms = page.shownMs + (page.visibleSince ? Date.now() - page.visibleSince : 0)
    return Math.round(ms / 1000)
  }

  function trackScroll() {
    if (!page) return
    var doc = d.documentElement
    var height = Math.max(doc.scrollHeight - w.innerHeight, 1)
    var pct = Math.min(100, Math.round(((w.scrollY || doc.scrollTop) / height) * 100))
    if (pct > page.scroll) page.scroll = pct
  }

  function engage() {
    if (!page) return
    send([{ id: uuid(), type: 'engage', pv: page.id, seconds: seconds(), scroll: page.scroll }])
  }

  function pageview() {
    if (w.location.href === lastUrl) return
    if (page) engage()
    lastUrl = w.location.href
    page = { id: uuid(), shownMs: 0, visibleSince: d.visibilityState === 'visible' ? Date.now() : 0, scroll: 0 }
    // Only the first page of a load carries the outside referrer; later ones are in-site.
    send([{ id: page.id, type: 'pageview', url: lastUrl, referrer: firstReferrer, w: w.innerWidth }])
    firstReferrer = ''
  }

  function onVisibility() {
    if (!page) return
    if (d.visibilityState === 'hidden') {
      if (page.visibleSince) page.shownMs += Date.now() - page.visibleSince
      page.visibleSince = 0
      engage()
    } else {
      page.visibleSince = Date.now()
    }
  }

  // Single-page apps: count route changes as pageviews.
  var push = w.history.pushState
  w.history.pushState = function () {
    var result = push.apply(this, arguments)
    pageview()
    return result
  }
  w.addEventListener('popstate', pageview)
  w.addEventListener('scroll', trackScroll, { passive: true })
  d.addEventListener('visibilitychange', onVisibility)
  w.addEventListener('pagehide', engage)

  pageview()

  // --- Conversions: the store's GA4 ecommerce events, and signalor.track() ---
  var CONVERSIONS = { add_to_cart: 'cart', begin_checkout: 'checkout', purchase: 'purchase' }
  var MAX_VALUE = 1000000

  function conversion(name, data) {
    data = data || {}
    var value = Number(data.value)
    var currency = typeof data.currency === 'string' && /^[A-Za-z]{3}$/.test(data.currency) ? data.currency : ''
    send([{
      id: uuid(),
      type: 'conversion',
      name: name,
      pv: page ? page.id : null,
      value: isFinite(value) && value > 0 ? Math.min(value, MAX_VALUE) : 0,
      currency: currency,
      order: String(data.transaction_id || data.order_id || '').slice(0, 64),
    }])
  }

  // dataLayer.push({ event: 'purchase', ecommerce: {...} }) or gtag('event', 'purchase', {...}).
  function fromDataLayer(entry) {
    if (!entry || typeof entry !== 'object') return
    var name = entry.event ? CONVERSIONS[entry.event] : entry[0] === 'event' && CONVERSIONS[entry[1]]
    if (name) conversion(name, entry.event ? entry.ecommerce || entry : entry[2])
  }

  var layer = (w.dataLayer = w.dataLayer || [])
  for (var i = 0; i < layer.length; i++) fromDataLayer(layer[i])
  var layerPush = layer.push
  layer.push = function () {
    for (var j = 0; j < arguments.length; j++) fromDataLayer(arguments[j])
    return layerPush.apply(layer, arguments)
  }

  // For stores without GA4 ecommerce: signalor.track('purchase', { value: 49.99, currency: 'GBP', order_id: '1042' })
  w.signalor = {
    track: function (name, data) {
      if (name === 'cart' || name === 'checkout' || name === 'purchase') conversion(name, data)
    },
  }
})(window, document, navigator)
