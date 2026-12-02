import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { credential, prepareProjects, projectEnvironment } from '../../images/pi-base/project-git.mjs'

const selected = 'a'.repeat(32)
const job = { chat_id: 'c'.repeat(12), project_ids: [selected],
  project_remotes: { [selected]: 'owner/repository' }, project_credentials: [
  { full_name: 'owner/repository', token: 'turn-secret', expires_at: '2099-01-01T00:00:00Z' },
] }

function credentialEnvironment(t) {
  const root = mkdtempSync(join(tmpdir(), 'nautionette-credentials-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const credentialsFile = join(root, 'current.json')
  writeFileSync(credentialsFile, JSON.stringify(job.project_credentials), { mode: 0o600 })
  return projectEnvironment(job, { credentialsFile })
}

function replaceCredentials(environment, credentials) {
  const path = environment.NAUTIONETTE_PROJECT_CREDENTIALS_FILE
  writeFileSync(`${path}.next`, JSON.stringify(credentials), { mode: 0o600 })
  renameSync(`${path}.next`, path)
}

test('Git credentials only match selected HTTPS GitHub repositories and expire', (t) => {
  const environment = credentialEnvironment(t)
  const request = 'protocol=https\nhost=github.com\npath=owner/repository.git\n\n'
  assert.equal(credential(request, environment), 'username=x-access-token\npassword=turn-secret\n\n')
  assert.equal(credential(request.replace('owner/repository', 'owner/other'), environment), '')
  assert.equal(credential(request.replace('github.com', 'other.example.com'), environment), '')
  assert.equal(credential(request.replace('protocol=https', 'protocol=http'), environment), '')
  assert.equal(credential(request.replace('owner/repository', 'owner/../repository'), environment), '')
  replaceCredentials(environment, [
    { ...job.project_credentials[0], expires_at: '2000-01-01T00:00:00Z' },
  ])
  assert.equal(credential(request, environment), '')
})

test('a fresh turn after a rename authorizes only the new canonical repository path', (t) => {
  const previous = credentialEnvironment(t)
  const environment = projectEnvironment({ ...job, project_remotes: { [selected]: 'owner/renamed' } }, {
    credentialsFile: previous.NAUTIONETTE_PROJECT_CREDENTIALS_FILE,
  })
  replaceCredentials(environment, [{ ...job.project_credentials[0], full_name: 'owner/renamed' }])
  assert.equal(credential('protocol=https\nhost=github.com\npath=owner/repository.git\n\n', environment), '')
  assert.match(credential('protocol=https\nhost=github.com\npath=owner/renamed.git\n\n', environment), /password=turn-secret/)
})

test('Git settings authorize only mounted safe directories and never persist credentials', () => {
  assert.deepEqual(projectEnvironment({}), {})
  const environment = projectEnvironment(job)
  const entries = Array.from({ length: Number(environment.GIT_CONFIG_COUNT) }, (_, index) =>
    [environment[`GIT_CONFIG_KEY_${index}`], environment[`GIT_CONFIG_VALUE_${index}`]])
  assert.deepEqual(entries.filter(([key]) => key === 'safe.directory'), [
    ['safe.directory', `/projects/${selected}`],
    ['safe.directory', `/projects/.sessions/${selected}/${job.chat_id}`],
    ['safe.directory', `/project-repositories/${selected}`],
  ])
  assert.ok(entries.some(([key, value]) => key === 'credential.useHttpPath' && value === 'true'))
  assert.ok(entries.some(([key, value]) => key === 'http.followRedirects' && value === 'false'))
})

test('Git invokes the credential helper and sees rotation without restarting its parent', (t) => {
  const environment = { ...process.env, ...credentialEnvironment(t),
    GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' }
  const helper = fileURLToPath(new URL('../../images/pi-base/project-git.mjs', import.meta.url))
  environment.GIT_CONFIG_VALUE_1 = `!node "${helper}"`
  const result = execFileSync('git', ['credential', 'fill'], {
    env: environment, encoding: 'utf8', input: 'url=https://github.com/owner/repository.git\n\n',
    stdio: ['pipe', 'pipe', 'pipe'],
  })
  assert.match(result, /password=turn-secret/)
  replaceCredentials(environment, [{ ...job.project_credentials[0], token: 'renewed-secret' }])
  assert.match(execFileSync('git', ['credential', 'fill'], {
    env: environment, encoding: 'utf8', input: 'url=https://github.com/owner/repository.git\n\n',
    stdio: ['pipe', 'pipe', 'pipe'],
  }), /password=renewed-secret/)
  assert.throws(() => execFileSync('git', ['credential', 'fill'], {
    env: environment, input: 'url=https://github.com/owner/unselected.git\n\n', stdio: 'pipe',
  }))
})

test('the same environment works across multiple one-hour token lifetimes', (t) => {
  const environment = credentialEnvironment(t)
  t.mock.timers.enable({ apis: ['Date'], now: new Date('2026-01-01T00:00:00Z').getTime() })
  const request = 'protocol=https\nhost=github.com\npath=owner/repository\n\n'
  for (let hour = 1; hour <= 3; hour++) {
    replaceCredentials(environment, [{ ...job.project_credentials[0], token: `token-${hour}`,
      expires_at: new Date(Date.now() + 3600000).toISOString() }])
    t.mock.timers.tick(3599000)
    assert.match(credential(request, environment), new RegExp(`password=token-${hour}`))
    t.mock.timers.tick(2000)
    assert.equal(credential(request, environment), '')
  }
  assert.equal(environment.NAUTIONETTE_PROJECT_CREDENTIALS, undefined)
  assert.ok(!JSON.stringify(environment).includes('turn-secret'))
})

test('corrupt or missing files fail closed without printing credentials; rotation cannot expand scope', (t) => {
  const environment = credentialEnvironment(t)
  const request = 'protocol=https\nhost=github.com\npath=owner/repository.git\n\n'
  writeFileSync(environment.NAUTIONETTE_PROJECT_CREDENTIALS_FILE, 'sensitive-invalid-json')
  assert.throws(() => credential(request, environment), { message: 'Git credentials are unavailable; automatic renewal may be retrying' })
  rmSync(environment.NAUTIONETTE_PROJECT_CREDENTIALS_FILE)
  assert.throws(() => credential(request, environment), /unavailable/)
  replaceCredentials(environment, [{ ...job.project_credentials[0], full_name: 'owner/unselected' }])
  assert.equal(credential(request.replace('owner/repository', 'owner/unselected'), environment), '')
  assert.equal(credential(request, environment), '')
})

for (const empty of [false, true]) {
  test(`chat worktrees keep independent detached HEADs and preserve work across turns (empty=${empty})`, () => {
    const root = mkdtempSync(join(tmpdir(), 'nautionette-worktrees-'))
    const environment = { ...process.env, GIT_AUTHOR_NAME: 'Test', GIT_AUTHOR_EMAIL: 'test@example.test',
      GIT_COMMITTER_NAME: 'Test', GIT_COMMITTER_EMAIL: 'test@example.test' }
    const git = (...args) => execFileSync('git', args, { env: environment, encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] }).trim()
    try {
      const remote = join(root, 'remote.git')
      const metadataRoot = join(root, 'repositories')
      const metadata = join(metadataRoot, selected)
      mkdirSync(metadataRoot)
      git('init', '--bare', '-b', 'main', remote)
      if (!empty) {
        const seed = join(root, 'seed')
        git('clone', remote, seed)
        writeFileSync(join(seed, 'base.txt'), 'baseline\n')
        git('-C', seed, 'add', '.')
        git('-C', seed, 'commit', '-m', 'Initial')
        git('-C', seed, 'push', 'origin', 'main')
      }
      git('clone', '--bare', remote, metadata)
      git('--git-dir', metadata, 'remote', 'set-url', 'origin', 'https://offline.invalid/unreachable.git')
      const firstRoot = join(root, 'first-container')
      const secondRoot = join(root, 'second-container')
      const first = { ...job, project_remotes: {}, project_baselines: { [selected]: 'main' } }
      const second = { ...first, chat_id: 'd'.repeat(12) }
      prepareProjects(first, { projectsRoot: firstRoot, repositoriesRoot: metadataRoot })
      prepareProjects(second, { projectsRoot: secondRoot, repositoriesRoot: metadataRoot })
      const firstPath = join(firstRoot, selected)
      const secondPath = join(secondRoot, selected)
      const baselineRef = `refs/nautionette/chats/${first.chat_id}`
      const baseline = git('--git-dir', metadata, 'rev-parse', baselineRef)
      assert.equal(baseline, git('-C', firstPath, 'rev-parse', 'HEAD'))
      assert.equal(git('-C', firstPath, 'rev-parse', '--abbrev-ref', 'HEAD'), 'HEAD')
      assert.equal(git('-C', secondPath, 'rev-parse', '--abbrev-ref', 'HEAD'), 'HEAD')
      git('--git-dir', metadata, 'remote', 'set-url', 'origin', remote)
      writeFileSync(join(firstPath, 'first.txt'), 'first chat\n')
      git('-C', firstPath, 'add', '.')
      git('-C', firstPath, 'commit', '-m', 'First chat')
      const firstHead = git('-C', firstPath, 'rev-parse', 'HEAD')
      assert.notEqual(firstHead, git('-C', secondPath, 'rev-parse', 'HEAD'))
      assert.equal(existsSync(join(secondPath, 'first.txt')), false)
      writeFileSync(join(firstPath, 'unfinished.txt'), 'keep this\n')
      prepareProjects(first, { projectsRoot: firstRoot, repositoriesRoot: metadataRoot })
      assert.equal(git('-C', firstPath, 'rev-parse', 'HEAD'), firstHead)
      assert.equal(git('--git-dir', metadata, 'rev-parse', baselineRef), baseline)
      assert.notEqual(baseline, firstHead)
      assert.equal(readFileSync(join(firstPath, 'unfinished.txt'), 'utf8'), 'keep this\n')
      git('-C', firstPath, 'push', 'origin', 'HEAD:refs/heads/main')
      assert.equal(git('--git-dir', remote, 'show', 'main:first.txt'), 'first chat')
      assert.equal(git('--git-dir', metadata, 'for-each-ref', '--format=%(refname)', 'refs/heads'), empty ? '' : 'refs/heads/main')
      // A rename updates only origin: local commits, dirty files and chat refs survive.
      const renamed = { ...first, project_remotes: { [selected]: 'owner/renamed' } }
      prepareProjects(renamed, { projectsRoot: firstRoot, repositoriesRoot: metadataRoot })
      assert.equal(git('-C', firstPath, 'remote', 'get-url', 'origin'), 'https://github.com/owner/renamed.git')
      assert.equal(git('-C', firstPath, 'rev-parse', 'HEAD'), firstHead)
      assert.equal(git('--git-dir', metadata, 'rev-parse', baselineRef), baseline)
      assert.equal(readFileSync(join(firstPath, 'unfinished.txt'), 'utf8'), 'keep this\n')
      git('--git-dir', metadata, 'remote', 'set-url', 'origin', remote)
      writeFileSync(join(secondPath, 'second.txt'), 'second chat\n')
      git('-C', secondPath, 'add', '.')
      git('-C', secondPath, 'commit', '-m', 'Second chat')
      assert.throws(() => git('-C', secondPath, 'push', 'origin', 'HEAD:refs/heads/main'))
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })
}

test('prepareProjects accepts prefixed prj_ and ch_ identities and rejects invalid prefixes', () => {
  const root = mkdtempSync(join(tmpdir(), 'nautionette-prefixed-id-'))
  const environment = {
    ...process.env,
    GIT_AUTHOR_NAME: 'Test',
    GIT_AUTHOR_EMAIL: 'test@example.test',
    GIT_COMMITTER_NAME: 'Test',
    GIT_COMMITTER_EMAIL: 'test@example.test',
  }
  const git = (...args) =>
    execFileSync('git', args, { env: environment, encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] }).trim()
  try {
    const projectId = `prj_${'a'.repeat(32)}`
    const chatId = `ch_${'c'.repeat(12)}`
    const remote = join(root, 'remote.git')
    const seed = join(root, 'seed')
    const metadataRoot = join(root, 'repositories')
    const metadata = join(metadataRoot, projectId)
    const projectsRoot = join(root, 'projects')
    mkdirSync(metadataRoot)
    git('init', '--bare', '-b', 'main', remote)
    git('clone', remote, seed)
    writeFileSync(join(seed, 'README.md'), 'prefixed\n')
    git('-C', seed, 'add', 'README.md')
    git('-C', seed, 'commit', '-m', 'Initial')
    git('-C', seed, 'push', 'origin', 'main')
    git('clone', '--bare', remote, metadata)

    prepareProjects(
      { chat_id: chatId, project_ids: [projectId], project_remotes: {}, project_baselines: { [projectId]: 'main' } },
      { projectsRoot, repositoriesRoot: metadataRoot },
    )
    assert.equal(readFileSync(join(projectsRoot, projectId, 'README.md'), 'utf8'), 'prefixed\n')

    assert.throws(
      () => prepareProjects({ chat_id: `bad_${'c'.repeat(12)}`, project_ids: [projectId] }, { projectsRoot, repositoriesRoot: metadataRoot }),
      /Invalid project worktree identity/,
    )
    assert.throws(
      () => prepareProjects({ chat_id: chatId, project_ids: [`bad_${'a'.repeat(32)}`] }, { projectsRoot, repositoriesRoot: metadataRoot }),
      /Invalid project worktree identity/,
    )
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})