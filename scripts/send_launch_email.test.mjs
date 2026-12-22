// Run with: node --test scripts/send_launch_email.test.mjs
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, it } from 'node:test'

import {
  CONFIRM_ABOVE,
  FROM_EMAIL,
  LINKS,
  SUBJECT,
  buildPayload,
  checkConfirmation,
  deliver,
  parseArgs,
  planRecipients,
  readEmails,
  render,
} from './send_launch_email.mjs'

const csv = text => {
  const path = join(mkdtempSync(join(tmpdir(), 'launch-')), 'list.csv')
  writeFileSync(path, text)
  return path
}

describe('render', () => {
  const { html, text } = render()

  it('fills every link and leaves no token behind', () => {
    for (const body of [html, text]) {
      assert.ok(body.includes(LINKS.signUp))
      assert.ok(body.includes(LINKS.signIn))
      assert.ok(body.includes(LINKS.videoPage))
      assert.ok(!body.includes('{{'))
    }
  })

  it('puts the video before the headline and carries the brand mark', () => {
    assert.ok(html.indexOf('signalor-agent.gif') < html.indexOf('Now live'))
    assert.ok(html.includes('signalor-mark.png'))
  })

  it('tells people how to opt out', () => {
    assert.match(html, /unsubscribe/i)
    assert.match(text, /unsubscribe/i)
  })
})

describe('planRecipients', () => {
  it('sets aside invalid, duplicate and opted-out addresses', () => {
    const plan = planRecipients(
      ['A@x.com', 'a@x.com', 'not-an-email', 'b@x.com', 'c@x.com', ''],
      ['C@x.com'],
    )
    assert.deepEqual(plan.valid, ['a@x.com', 'b@x.com'])
    assert.deepEqual(plan.invalid, ['not-an-email'])
    assert.deepEqual(plan.suppressed, ['c@x.com'])
    assert.deepEqual(plan.duplicates, ['a@x.com'])
  })
})

describe('readEmails', () => {
  it('uses the email column when there is a header', () => {
    assert.deepEqual(readEmails(csv('brand_name,Email\nAcme,a@x.com\nGlobex,b@x.com\n')), [
      'a@x.com',
      'b@x.com',
    ])
  })

  it('uses the first column when there is no header', () => {
    assert.deepEqual(readEmails(csv('a@x.com,Acme\nb@x.com,Globex\n')), ['a@x.com', 'b@x.com'])
  })

  it('copes with quoted cells and Windows line endings', () => {
    assert.deepEqual(readEmails(csv('"Acme, Inc",email\r\n"Acme, Inc",a@x.com\r\n')), ['a@x.com'])
  })
})

describe('parseArgs', () => {
  it('is a dry run unless --send is given', () => {
    assert.equal(parseArgs(['--to', 'a@x.com']).send, false)
    assert.equal(parseArgs(['--to', 'a@x.com', '--send']).send, true)
  })

  it('collects several --to addresses and the confirm count', () => {
    const args = parseArgs(['--to', 'a@x.com', 'b@x.com', '--send', '--confirm-count', '2'])
    assert.deepEqual(args.to, ['a@x.com', 'b@x.com'])
    assert.equal(args.confirmCount, 2)
  })

  it('rejects an unknown option instead of ignoring it', () => {
    assert.throws(() => parseArgs(['--sned']), /Unknown option/)
  })
})

describe('buildPayload', () => {
  it('is one message to one person, from hello@signalor.ai', () => {
    const payload = buildPayload('a@x.com', { html: '<p>x</p>', text: 'x' })
    assert.equal(payload.from, 'Signalor <hello@signalor.ai>')
    assert.equal(payload.from, FROM_EMAIL)
    assert.deepEqual(payload.to, ['a@x.com'])
    assert.equal(payload.subject, SUBJECT)
    assert.equal(payload.cc, undefined)
    assert.equal(payload.bcc, undefined)
  })

  it('carries a list-unsubscribe header so mail apps can offer opt-out', () => {
    const payload = buildPayload('a@x.com', { html: 'h', text: 't' })
    assert.match(payload.headers['List-Unsubscribe'], /^<mailto:hello@signalor\.ai/)
  })
})

describe('checkConfirmation', () => {
  it('lets a small live send through without a count', () => {
    assert.doesNotThrow(() => checkConfirmation(CONFIRM_ABOVE, undefined))
  })

  it('refuses a large live send without the right count', () => {
    assert.throws(() => checkConfirmation(6, undefined), /--confirm-count 6/)
    assert.throws(() => checkConfirmation(6, 5), /--confirm-count 6/)
    assert.doesNotThrow(() => checkConfirmation(6, 6))
  })
})

describe('deliver', () => {
  const body = { html: 'h', text: 't' }
  const noWait = async () => {}

  it('posts one request per person with the key as a bearer token', async () => {
    const calls = []
    const fetchFn = async (url, init) => {
      calls.push({ url, init })
      return { ok: true, status: 200, json: async () => ({ id: 'msg' }) }
    }
    const result = await deliver(['a@x.com', 'b@x.com'], body, { apiKey: 'k', fetchFn, wait: noWait })
    assert.equal(calls.length, 2)
    assert.equal(calls[0].url, 'https://api.resend.com/emails')
    assert.equal(calls[0].init.headers.Authorization, 'Bearer k')
    assert.deepEqual(JSON.parse(calls[1].init.body).to, ['b@x.com'])
    assert.deepEqual(result, { sent: ['a@x.com', 'b@x.com'], failed: [] })
  })

  it('reports a failure, keeps going, and never prints the key', async () => {
    const replies = [
      { ok: false, status: 403, text: async () => 'domain not verified' },
      { ok: true, status: 200, json: async () => ({ id: 'msg' }) },
    ]
    const fetchFn = async () => replies.shift()
    const result = await deliver(['a@x.com', 'b@x.com'], body, {
      apiKey: 'SECRET-KEY',
      fetchFn,
      wait: noWait,
    })
    assert.deepEqual(result.sent, ['b@x.com'])
    assert.equal(result.failed[0].address, 'a@x.com')
    assert.match(result.failed[0].reason, /403/)
    assert.ok(!JSON.stringify(result).includes('SECRET-KEY'))
  })

  it('treats a network error as a failure for that person only', async () => {
    const replies = [new Error('offline'), { ok: true, status: 200, json: async () => ({}) }]
    const fetchFn = async () => {
      const next = replies.shift()
      if (next instanceof Error) throw next
      return next
    }
    const result = await deliver(['a@x.com', 'b@x.com'], body, { apiKey: 'k', fetchFn, wait: noWait })
    assert.deepEqual(result.sent, ['b@x.com'])
    assert.equal(result.failed.length, 1)
  })
})
