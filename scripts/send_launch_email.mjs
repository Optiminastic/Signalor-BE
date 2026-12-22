#!/usr/bin/env node
// Send the "signalor.ai is live" announcement from hello@signalor.ai through Resend.
//
// A dry run unless --send is given. The Resend key is read from the RESEND_API_KEY
// environment variable of the terminal you run this in. It is never a command-line
// argument, never printed, and never written to a file.
//
//   node scripts/send_launch_email.mjs --to me@example.com                 (dry run)
//   node scripts/send_launch_email.mjs --to me@example.com --send          (real send)
//   node scripts/send_launch_email.mjs --csv leads.csv --suppress out.csv  (dry run)
//   node scripts/send_launch_email.mjs --csv leads.csv --send --confirm-count 42
//
// The same email as `manage.py send_launch_email`; both read the templates in
// apps/accounts/email_templates/.

import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'

export const FROM_EMAIL = 'Signalor <hello@signalor.ai>'
export const SUBJECT = 'ChatGPT is gossiping about your brand (signalor.ai is live)'
export const LINKS = {
  signUp: 'https://signalor.ai/sign-up',
  signIn: 'https://signalor.ai/sign-in',
  videoPage: 'https://get.signalor.ai',
  videoGif: 'https://signalor.ai/get/signalor-agent.gif',
  mark: 'https://signalor.ai/email/signalor-mark.png',
}
export const CONFIRM_ABOVE = 5

const RESEND_URL = 'https://api.resend.com/emails'
const USER_AGENT = 'signalor-launch-email/1.0'
const MS_BETWEEN_SENDS = 600 // Resend allows about two requests a second by default
const TEMPLATE_DIR = new URL('../apps/accounts/email_templates/', import.meta.url)
const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
const REASON_MAX = 200

const TOKENS = {
  '{{SIGN_UP_URL}}': LINKS.signUp,
  '{{SIGN_IN_URL}}': LINKS.signIn,
  '{{VIDEO_PAGE_URL}}': LINKS.videoPage,
  '{{VIDEO_GIF_URL}}': LINKS.videoGif,
  '{{MARK_URL}}': LINKS.mark,
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

function fill(name) {
  let body = readFileSync(new URL(name, TEMPLATE_DIR), 'utf8')
  for (const [token, value] of Object.entries(TOKENS)) body = body.replaceAll(token, value)
  return body
}

export function render() {
  return { html: fill('launch_announcement.html'), text: fill('launch_announcement.txt') }
}

export function planRecipients(addresses, suppressed = []) {
  const blocked = new Set(suppressed.map(a => a.trim().toLowerCase()).filter(Boolean))
  const plan = { valid: [], invalid: [], suppressed: [], duplicates: [] }
  const seen = new Set()
  for (const raw of addresses) {
    const address = raw.trim().toLowerCase()
    if (!address) continue
    if (!EMAIL_PATTERN.test(address)) plan.invalid.push(address)
    else if (seen.has(address)) plan.duplicates.push(address)
    else if (blocked.has(address)) plan.suppressed.push(address)
    else plan.valid.push(address)
    seen.add(address)
  }
  return plan
}

function parseCsv(text) {
  const rows = []
  let row = []
  let cell = ''
  let quoted = false
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i]
    if (quoted) {
      if (char === '"' && text[i + 1] === '"') {
        cell += '"'
        i += 1
      } else if (char === '"') quoted = false
      else cell += char
    } else if (char === '"') quoted = true
    else if (char === ',') {
      row.push(cell)
      cell = ''
    } else if (char === '\n' || char === '\r') {
      if (char === '\r' && text[i + 1] === '\n') i += 1
      row.push(cell)
      cell = ''
      if (row.some(c => c.trim())) rows.push(row)
      row = []
    } else cell += char
  }
  row.push(cell)
  if (row.some(c => c.trim())) rows.push(row)
  return rows
}

/** Addresses from a CSV: the "email" column if there is a header, else the first column. */
export function readEmails(path) {
  const rows = parseCsv(readFileSync(path, 'utf8').replace(/^\uFEFF/, ''))
  if (rows.length === 0) return []
  const header = rows[0].map(c => c.trim().toLowerCase())
  const column = header.indexOf('email')
  if (column >= 0) return rows.slice(1).map(r => r[column] ?? '')
  return rows.map(r => r[0])
}

export function parseArgs(argv) {
  const args = { to: [], csv: null, suppress: null, send: false, confirmCount: undefined, help: false }
  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i]
    if (flag === '--send') args.send = true
    else if (flag === '--help') args.help = true
    else if (flag === '--csv') args.csv = argv[(i += 1)]
    else if (flag === '--suppress') args.suppress = argv[(i += 1)]
    else if (flag === '--confirm-count') args.confirmCount = Number(argv[(i += 1)])
    else if (flag === '--to') {
      while (argv[i + 1] && !argv[i + 1].startsWith('--')) args.to.push(argv[(i += 1)])
    } else throw new Error(`Unknown option: ${flag}`)
  }
  return args
}

export function buildPayload(address, { html, text }) {
  return {
    from: FROM_EMAIL,
    to: [address],
    subject: SUBJECT,
    html,
    text,
    headers: { 'List-Unsubscribe': '<mailto:hello@signalor.ai?subject=unsubscribe>' },
  }
}

export function checkConfirmation(count, confirmed) {
  if (count > CONFIRM_ABOVE && confirmed !== count) {
    throw new Error(`This would email ${count} people. Re-run with --confirm-count ${count} to confirm.`)
  }
}

async function sendOne(address, body, { apiKey, fetchFn }) {
  try {
    const res = await fetchFn(RESEND_URL, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
        'User-Agent': USER_AGENT,
      },
      body: JSON.stringify(buildPayload(address, body)),
    })
    if (res.ok) return null
    const detail = (await res.text()).slice(0, REASON_MAX)
    return `HTTP ${res.status}: ${detail}`
  } catch (error) {
    return `network error: ${error.message}`
  }
}

export async function deliver(recipients, body, { apiKey, fetchFn = fetch, wait = sleep }) {
  const result = { sent: [], failed: [] }
  for (const [index, address] of recipients.entries()) {
    if (index > 0) await wait(MS_BETWEEN_SENDS)
    const reason = await sendOne(address, body, { apiKey, fetchFn })
    if (reason === null) result.sent.push(address)
    else result.failed.push({ address, reason })
  }
  return result
}

function report(plan, live) {
  const lines = [live ? 'SEND' : 'DRY RUN (nothing will be sent; add --send to send)']
  lines.push(`From:    ${FROM_EMAIL}`, `Subject: ${SUBJECT}`, `${plan.valid.length} recipient(s):`)
  lines.push(...plan.valid.map(a => `  ${a}`))
  const skipped = [
    ['skipped, not an email address', plan.invalid],
    ['skipped, opted out', plan.suppressed],
    ['skipped, listed twice', plan.duplicates],
  ]
  for (const [label, items] of skipped) {
    if (items.length) lines.push(`${items.length} ${label}: ${items.join(', ')}`)
  }
  console.log(lines.join('\n'))
}

function collectAddresses(args) {
  const addresses = [...args.to]
  if (args.csv) addresses.push(...readEmails(args.csv))
  const suppressed = args.suppress ? readEmails(args.suppress) : []
  return planRecipients(addresses, suppressed)
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  if (args.help) return console.log('See the comment at the top of scripts/send_launch_email.mjs')
  const plan = collectAddresses(args)
  if (plan.valid.length === 0) throw new Error('No valid recipients. Give --to or --csv with a good address.')
  report(plan, args.send)
  if (!args.send) return
  const apiKey = process.env.RESEND_API_KEY
  if (!apiKey) throw new Error('RESEND_API_KEY is not set in this terminal. Set it, then run again.')
  checkConfirmation(plan.valid.length, args.confirmCount)
  const { sent, failed } = await deliver(plan.valid, render(), { apiKey })
  console.log(`Done: sent ${sent.length}, failed ${failed.length}.`)
  for (const f of failed) console.log(`  failed ${f.address}: ${f.reason}`)
  if (failed.length) process.exitCode = 1
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    console.error(`Error: ${error.message}`)
    process.exitCode = 1
  })
}
