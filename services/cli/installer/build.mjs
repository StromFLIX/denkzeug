// Bake the exact CLI sources and npm lock from this deployment into both launchers.
import { readFile, readdir, mkdir, writeFile } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'

const here = dirname(fileURLToPath(import.meta.url))
const cli = resolve(here, '..')
const destination = process.argv[2]
const instanceTemplate = process.argv[3] === '--instance-template'
if (!destination) throw new Error('Usage: node installer/build.mjs <destination>')

// Pin Node's official binaries and their SHA-256 digests. Update together from
// https://nodejs.org/dist/<version>/SHASUMS256.txt when updating the runtime.
const node = 'v24.24.0'
const checksums = {
  'darwin-arm64': 'a729e07b7a04780eaf657544ab0a6d6c25a64a06f835cbc4caf50d9fe4126e14',
  'darwin-x64': '584e8ea7a28ae61bd74d550c23883026b6febf7c0def35588a0ff62128875272',
  'linux-arm64': 'b6f6681e3560e4d61ffbcd6686e25640624276f4b6b28015647bbeee0fb9a5a8',
  'linux-x64': 'dde10a3a9dc4b3a942ecd0aef322dd9ed3ad869eebe7988cfba8101efd6ea937',
  'win-arm64': 'e182bd1026a6811c5ef22d8380dcc0bbb78006f752ee911f830f9b418e0da22f',
  'win-x64': '97cde0e6f2bfc44422cdb37ea507ca06f257b8bd70852ee532d44684e46561fc'
}

const files = {}
for (const name of ['package.json', 'package-lock.json', 'installer/install.mjs']) {
  files[name] = await readFile(join(cli, name), 'utf8')
}
for (const dir of ['bin', 'src']) {
  for (const entry of (await readdir(join(cli, dir), { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name, 'en'))) {
    if (!entry.isFile() || !/^[\w.-]+\.mjs$/.test(entry.name)) throw new Error(`Unexpected CLI build entry: ${dir}/${entry.name}`)
    files[`${dir}/${entry.name}`] = await readFile(join(cli, dir, entry.name), 'utf8')
  }
}
const payload = gzipSync(JSON.stringify(files), { level: 9 }).toString('base64').match(/.{1,76}/g).join('\n')
const program = `import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { gunzipSync } from 'node:zlib';
const [work, mode, runtime] = process.argv.slice(2);
const origin = Buffer.from('${instanceTemplate ? '@@INSTANCE_ORIGIN@@' : ''}', 'base64').toString('utf8');
const source = join(work, 'cli');
const files = JSON.parse(gunzipSync(Buffer.from(\`
${payload}
\`, 'base64')));
try {
  for (const [name, content] of Object.entries(files)) {
    const path = join(source, name);
    await mkdir(dirname(path), { recursive: true });
    await writeFile(path, content, { flag: 'wx' });
  }
  const launch = mode === '--launch';
  const entry = await (await import(pathToFileURL(join(source, 'installer/install.mjs')))).install(source, runtime, origin, { launch });
  if (launch && process.platform === 'win32') {
    await writeFile(join(work, 'entry.txt'), entry, { flag: 'wx' });
  }
} catch (error) {
  console.error('Denkzeug installer: ' + error.message);
  process.exitCode = 1;
}`

await mkdir(destination, { recursive: true })
for (const file of ['install.sh', 'install.ps1']) {
  let template = await readFile(join(here, `${file}.in`), 'utf8')
  for (const [name, value] of Object.entries({ 'NODE_VERSION': node, 'PROGRAM': program, ...checksums })) {
    template = template.replaceAll(`@@${name}@@`, () => value)
  }
  if (/@@[\w-]+@@/.test(template.replace('@@INSTANCE_ORIGIN@@', ''))) throw new Error(`Unexpanded placeholder in ${file}`)
  await writeFile(join(destination, file), template)
}
