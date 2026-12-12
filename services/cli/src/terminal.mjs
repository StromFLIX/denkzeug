// Startup and setup output only. Once Pi starts, its own theme owns the terminal.
export function terminal (stream = process.stdout, env = process.env) {
  const color = Boolean(stream.isTTY) && env.TERM !== 'dumb' && !env.NO_COLOR && env.FORCE_COLOR !== '0'
  const style = (code, text) => color ? `\x1b[${code}m${text}\x1b[0m` : text
  const strong = text => style(1, text)
  const accent = text => style(94, text)
  const badge = text => color ? style('1;7', ` ${text} `) : text
  const write = (...lines) => stream.write(`${lines.join('\n')}\n`)
  return {
    write,
    strong,
    badge,
    heading (title) {
      const label = `Denkzeug / ${title}`
      write('', `  ${strong('Denkzeug')}${accent(' / ')}${strong(title)}`,
        `  ${accent((color ? '─' : '-').repeat(label.length))}`, '')
    },
    step (text) { write(`  ${color ? accent('›') : '>'} ${text}`) },
    success (text) { write(`  ${style('1;32', 'OK')}  ${strong(text)}`) },
    error (text) {
      write(`${style('1;31', 'Denkzeug:')} ${terminalText(text)}`)
    }
  }
}

export const terminalText = value => String(value).replace(/[\x00-\x1f\x7f-\x9f]/g, ' ')
