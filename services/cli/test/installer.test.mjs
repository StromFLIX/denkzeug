import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdir, mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { delimiter, dirname, join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const build = fileURLToPath(new URL('../installer/build.mjs', import.meta.url))
const windows = process.platform === 'win32'

function run (command, args, options) {
  const r = spawnSync(command, args, { ...options, encoding: 'utf8', timeout: 180_000 })
  if (r.error) throw r.error
  return r
}

function succeeded (r) {
  assert.equal(r.status, 0, `${r.stdout}\n${r.stderr}`)
  return r.stdout
}

test('installer works in a home with spaces and updates only its managed launcher', { timeout: 240_000 }, async () => {
  // The shell installer intentionally refuses root. CI runner users are not root.
  if (!windows && process.getuid() === 0) return
  const sandbox = await mkdtemp(join(tmpdir(), 'denkzeug installer '))
  try {
    const home = join(sandbox, "test user's home")
    const target = join(sandbox, 'launchers')
    const bin = windows ? join(home, '.denkzeug-cli', 'bin') : join(home, '.local', 'bin')
    const launcher = join(bin, windows ? 'denkzeug.cmd' : 'denkzeug')
    const settings = join(home, '.denkzeug-cli', 'connection.json')
    await mkdir(dirname(settings), { recursive: true })
    await writeFile(settings, 'keep this account configuration')
    const origin = 'https://instance.example:8443'
    succeeded(run(process.execPath, [build, target, '--instance-template']))
    const template = await readFile(join(target, windows ? 'install.ps1' : 'install.sh'), 'utf8')
    assert.equal(template.split('@@INSTANCE_ORIGIN@@').length, 2)
    const script = template.replace('@@INSTANCE_ORIGIN@@', Buffer.from(origin).toString('base64'))
    assert.doesNotMatch(script, /@@[\w-]+@@/)
    const env = { ...process.env, HOME: home, USERPROFILE: home }
    const path = Object.keys(env).find(key => key.toLowerCase() === 'path') ?? 'PATH'
    env[path] = `${dirname(process.execPath)}${delimiter}${env[path]}`
    const fixture = join(target, 'instance-installer.ps1')
    if (windows) await writeFile(fixture, script)
    // Match the documented Windows command: evaluate downloaded text as a
    // scriptblock, with no stdin reader left running in Windows PowerShell.
    const install = () => windows
      ? run('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', '& ([scriptblock]::Create([IO.File]::ReadAllText($env:INSTALLER_FIXTURE))) -NoPath'],
        { env: { ...env, INSTALLER_FIXTURE: fixture } })
      : run('sh', [], { env, input: script })
    const output = succeeded(install())
    assert.match(output, /Denkzeug \/ CLI setup/)
    assert.match(output, /Installing dependencies[\s\S]*Checking the Pi runtime[\s\S]*Installed Denkzeug CLI/)
    assert.match(output, /Open Pi and connect/)
    assert.ok(output.includes(`Instance: ${origin}`))
    assert.doesNotMatch(output, /\x1b|added \d+ packages|npm notice/)
    const help = windows
      ? run('cmd.exe', ['/d', '/c', 'call', launcher, '--help'], { env })
      : run(launcher, ['--help'], { env })
    assert.match(succeeded(help), /denkzeug login/)
    const original = await readFile(launcher, 'utf8')
    const repeated = succeeded(install())
    assert.match(repeated, /Using the version already installed[\s\S]*Installed Denkzeug CLI/)
    assert.doesNotMatch(repeated, /Installing dependencies/)
    assert.equal(await readFile(launcher, 'utf8'), original)
    assert.equal(await readFile(settings, 'utf8'), 'keep this account configuration')
    const installs = await readdir(join(home, '.denkzeug-cli', 'install'))
    const deployed = installs.filter(name => name.startsWith('cli-'))
    assert.equal(deployed.length, 1)
    const binding = await readFile(join(home, '.denkzeug-cli', 'install', deployed[0], 'instance.json'), 'utf8')
    assert.deepEqual(JSON.parse(binding), { origin })
    assert.ok(!installs.some(name => name.startsWith('.setup.')))
    // Replace only the installed entry, leaving the real installer and launcher
    // in place. This tests handoff without contacting an instance or opening Pi.
    const entry = join(home, '.denkzeug-cli', 'install', deployed[0], 'bin', 'denkzeug.mjs')
    const resultFile = join(sandbox, 'launch-result.json')
    await writeFile(entry, `import { readdirSync, realpathSync, writeFileSync } from 'node:fs';
      const temporary = readdirSync(new URL('../../', import.meta.url)).some(name => name.startsWith('.setup.'));
      const result = JSON.stringify({ cwd: realpathSync(process.cwd()), stdin: !!process.stdin.isTTY, stdout: !!process.stdout.isTTY, temporary });
      writeFileSync(process.env.INSTALLER_RESULT, result);
      process.exitCode = 7;
    `)
    const launchEnv = { ...env, INSTALLER_FIXTURE: fixture, INSTALLER_RESULT: resultFile }
    if (windows) {
      const launched = run('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
        '& ([scriptblock]::Create([IO.File]::ReadAllText($env:INSTALLER_FIXTURE))) -NoPath -Launch; exit $LASTEXITCODE'],
      { cwd: home, env: launchEnv })
      assert.equal(launched.status, 7, `${launched.stdout}\n${launched.stderr}`)
      assert.doesNotMatch(launched.stdout, /Open Pi and connect/)
      const { cwd, temporary } = JSON.parse(await readFile(resultFile, 'utf8'))
      assert.deepEqual({ cwd, temporary }, { cwd: await realpath(home), temporary: false })
    } else {
      const withoutTerminal = run('sh', ['-s', '--', '--launch'], { env: launchEnv, input: script })
      assert.equal(withoutTerminal.status, 1)
      assert.match(withoutTerminal.stderr, /Open a terminal and run/)
      await assert.rejects(readFile(resultFile), { code: 'ENOENT' })
      if (process.platform === 'linux') {
        await writeFile(fixture, script)
        const launched = run('script', ['-qec', 'cat "$INSTALLER_FIXTURE" | sh -s -- --launch', '/dev/null'],
          { cwd: home, env: launchEnv })
        assert.equal(launched.status, 7, `${launched.stdout}\n${launched.stderr}`)
        assert.doesNotMatch(launched.stdout, /Open Pi and connect/)
        const result = JSON.parse(await readFile(resultFile, 'utf8'))
        assert.deepEqual(result, { cwd: await realpath(home), stdin: true, stdout: true, temporary: false })
      }
    }
    await writeFile(launcher, 'existing unmanaged command')
    const refused = install()
    assert.notEqual(refused.status, 0)
    assert.match(refused.stderr + refused.stdout, /Not replacing an unmanaged command/)
    assert.equal(await readFile(launcher, 'utf8'), 'existing unmanaged command')
  } finally { await rm(sandbox, { force: true, recursive: true }) }
})

// Exercise the real pinned download by removing Node and npm from PATH. This
// only requires outbound access to nodejs.org and npm, never an instance/key.
test('installer bootstraps official Node on a shell without Node or npm', {
  skip: process.platform !== 'linux' || process.env.DENKZEUG_TEST_NODE_BOOTSTRAP !== '1' || process.getuid?.() === 0,
  timeout: 240_000
}, async () => {
  const sandbox = await mkdtemp(join(tmpdir(), 'denkzeug-bootstrap-'))
  const bin = join(sandbox, 'path')
  try {
    await mkdir(bin)
    const { realpath, symlink } = await import('node:fs/promises')
    for (const command of ['uname', 'id', 'mkdir', 'mktemp', 'rm', 'curl', 'sha256sum', 'tar', 'gzip', 'mv']) {
      const source = succeeded(run('sh', ['-c', `command -v ${command}`])).trim()
      await symlink(await realpath(source), join(bin, command))
    }
    succeeded(run(process.execPath, [build, sandbox]))
    const script = await readFile(join(sandbox, 'install.sh'), 'utf8')
    const env = { ...process.env, HOME: sandbox, PATH: bin }
    assert.match(succeeded(run('/bin/sh', [], { env, input: script })), /Downloading official Node\.js/)
    assert.match(succeeded(run(join(sandbox, '.local', 'bin', 'denkzeug'), ['--help'], { env })), /denkzeug login/)
    assert.match(succeeded(run('/bin/sh', [], { env, input: script })), /Installed Denkzeug CLI/)
  } finally { await rm(sandbox, { force: true, recursive: true }) }
})
