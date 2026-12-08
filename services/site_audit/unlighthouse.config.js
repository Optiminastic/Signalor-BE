// Unlighthouse settings for the Site Audit.
// Fewer Chrome tabs at once: parallel tabs crash ("Target closed"), and one hung tab makes
// Unlighthouse time out and exit before writing its summary.
// In Docker, Chromium comes from the system (CHROME_PATH) and runs without its sandbox,
// which needs privileges a container does not have.
const inDocker = Boolean(process.env.CHROME_PATH)

export default {
  puppeteerClusterOptions: {
    // UNLIGHTHOUSE_CONCURRENCY=1 on the shared production server keeps Chromium to one tab.
    maxConcurrency: Number(process.env.UNLIGHTHOUSE_CONCURRENCY || 2),
  },
  ...(inDocker && {
    chrome: { useSystem: true },
    puppeteerOptions: {
      executablePath: process.env.CHROME_PATH,
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    },
  }),
  scanner: {
    // Each page is a full Lighthouse run (10-20 s on big sites). 6 pages keeps the audit
    // under 2 minutes. Must match LIGHTHOUSE_PAGES in engines.py (it drives the progress bar).
    maxRoutes: 6,
  },
}
