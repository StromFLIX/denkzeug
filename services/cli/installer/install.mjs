import { spawnSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { lstat, mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { delimiter, dirname, join } from 'node:path'
import { terminal, terminalText } from '../src/terminal.mjs'

const marker = 'Denkzeug CLI managed launcher'
const shellQuote = value => `'${value.replaceAll("'", "'\\''")}'`
const cmdQuote = value => `"${value.replaceAll('%', '%%')}"`

function run (command, args, options) {
  const child = spawnSync(command, args, options)
  if (child.error) throw child.error
  if (child.status !== 0) throw new Error(`Installation command failed (${child.signal || child.status}). Existing installs were not replaced.`)
}

function cmdLauncher (node, entry) {
  return `@echo off\r\nrem ${marker}\r\nsetlocal DisableDelayedExpansion\r\n${cmdQuote(node)} ${cmdQuote(entry)} %*\r\n`
}

async function installLauncher (bin, node, entry, windows) {
  const shim = join(bin, windows ? 'denkzeug.cmd' : 'denkzeug')
  const old = await lstat(shim).catch(error => { if (error.code !== 'ENOENT') throw error })
  const managed = windows ? `rem ${marker}` : `# ${marker}`
  if (old && (!old.isFile() || old.size > 4096 || (await readFile(shim, 'utf8')).split(/\r?\n/, 2)[1] !== managed)) {
    throw new Error(`Not replacing an unmanaged command at ${shim}. Move it aside and run the installer again.`)
  }
  const contents = windows ? cmdLauncher(node, entry) : `#!/bin/sh\n# ${marker}\nexec ${shellQuote(node)} ${shellQuote(entry)} "$@"\n`
  const temporary = join(bin, `.denkzeug-${randomUUID()}.tmp`)
  try {
    await writeFile(temporary, contents, { flag: 'wx', mode: 0o755 })
    await rename(temporary, shim)
  } finally { await rm(temporary, { force: true }) }
  return shim
}

export async function install (source, runtime = '', instance = '', { launch = false } = {}) {
  const ui = terminal()
  ui.heading('CLI setup')
  const { serverOrigin } = await import('../src/client.mjs')
  const origin = instance ? serverOrigin(instance) : ''
  const windows = process.platform === 'win32'
  const home = homedir()
  const root = join(home, '.denkzeug-cli', 'install')
  const bin = windows ? join(home, '.denkzeug-cli', 'bin') : join(home, '.local', 'bin')
  const node = process.execPath
  const npm = windows || runtime ? join(windows ? dirname(node) : dirname(dirname(node)),
    windows ? 'node_modules/npm/bin/npm-cli.js' : 'lib/node_modules/npm/bin/npm-cli.js') : null

  // The staged sources and lock are immutable. Re-running the same installer
  // with the same Node location reuses the already-tested version.
  const digest = createHash('sha256').update(node).update('\0').update(origin)
  for (const name of ['package.json', 'package-lock.json', ...await sourceFiles(source)]) {
    digest.update('\0').update(name).update('\0').update(await readFile(join(source, name)))
  }
  const destination = join(root, `cli-${digest.digest('hex').slice(0, 24)}`)
  const entry = join(destination, 'bin', 'denkzeug.mjs')
  const installed = () => lstat(entry).then(stat => stat.isFile(), error => { if (error.code === 'ENOENT') return false; throw error })
  if (!await installed()) {
    if (origin) await writeFile(join(source, 'instance.json'), JSON.stringify({ origin }), { flag: 'wx', mode: 0o600 })
    const env = { ...process.env }
    const path = Object.keys(env).find(key => key.toLowerCase() === 'path') || 'PATH'
    env[path] = [dirname(node), env[path]].filter(Boolean).join(delimiter)
    const options = { cwd: source, env, stdio: 'inherit' }
    const quiet = { ...options, stdio: ['ignore', 'ignore', 'inherit'] }
    const flags = ['ci', '--ignore-scripts', '--no-audit', '--no-fund', '--global=false', '--omit=dev', '--include=optional',
      '--no-progress', '--no-update-notifier', '--loglevel=error']
    ui.step('Installing dependencies')
    run(npm ? node : 'npm', npm ? [npm, ...flags] : flags, quiet)
    ui.step('Checking the Pi runtime')
    run(node, ['--input-type=module', '-e', 'await import("./src/pi.mjs")'], options)
    run(node, ['bin/denkzeug.mjs', '--help'], quiet)
    try { await rename(source, destination) } catch (error) { if (!await installed()) throw error }
  } else {
    ui.step('Using the version already installed')
  }
  await mkdir(bin, { recursive: true, mode: 0o755 })
  const shim = await installLauncher(bin, node, entry, windows)
  const path = Object.keys(process.env).find(key => key.toLowerCase() === 'path')
  const onPath = windows || process.env[path]?.split(delimiter).includes(bin)
  const command = onPath ? 'denkzeug' : '"$HOME/.local/bin/denkzeug"'
  ui.write('')
  ui.success('Installed Denkzeug CLI')
  if (launch) ui.write('')
  else ui.write(`  Location: ${terminalText(shim)}`, '',
    `  ${ui.strong(origin ? 'Open Pi and connect' : 'Sign in with an API key')}`,
    ...(origin ? [`  Instance: ${origin}`] : []),
    `    ${ui.strong(origin ? command : `${command} login https://your-instance.example`)}`, '')
  return entry
}

async function sourceFiles (source) {
  const entries = []
  for (const dir of ['bin', 'src']) {
    for (const name of (await readdir(join(source, dir))).sort()) entries.push(`${dir}/${name}`)
  }
  return entries
}
