import { randomUUID } from 'node:crypto'
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { archivedLines, mergeMarks, parseMarks, type Marks } from '../src/shared/marks.js'

const EMPTY: Marks = { archive: {}, seen: null }

async function replace(file: string, text: string): Promise<void> {
  const tmp = `${file}.${randomUUID()}.tmp`
  await writeFile(tmp, text, { mode: 0o600 })
  await rename(tmp, file)
}

export function createMarksStore(dir: string) {
  const file = path.join(dir, 'marks.json')
  let queue: Promise<unknown> = Promise.resolve()

  const load = async (): Promise<Marks> => {
    const text = await readFile(file, 'utf8').catch((err: NodeJS.ErrnoException) => {
      if (err.code === 'ENOENT') return ''
      throw err
    })
    try {
      return parseMarks(JSON.parse(text)) ?? EMPTY
    } catch {
      return EMPTY
    }
  }

  const merge = (incoming: Marks): Promise<Marks> => {
    const run = async () => {
      const current = await load()
      const next = mergeMarks(current, incoming)
      if (JSON.stringify(next) === JSON.stringify(current)) return current
      await mkdir(dir, { recursive: true, mode: 0o700 })
      await replace(file, JSON.stringify(next))
      await replace(path.join(dir, 'archived.tsv'), archivedLines(next))
      return next
    }
    const next = queue.then(run, run)
    queue = next.catch(() => undefined)
    return next
  }

  return { load, merge }
}
