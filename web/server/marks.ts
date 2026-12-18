import { randomUUID } from 'node:crypto'
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { archivedLines, mergeMarks, readMarks, type Marks } from '../src/shared/marks.js'

const EMPTY: Marks = { archive: {}, seen: null }

interface Stored {
  marks: Marks
  damaged: boolean
}

async function replace(file: string, text: string): Promise<void> {
  const tmp = `${file}.${randomUUID()}.tmp`
  await writeFile(tmp, text, { mode: 0o600 })
  await rename(tmp, file)
}

export function createMarksStore(dir: string) {
  const file = path.join(dir, 'marks.json')
  let queue: Promise<unknown> = Promise.resolve()

  const read = async (): Promise<Stored> => {
    const text = await readFile(file, 'utf8').catch((err: NodeJS.ErrnoException) => {
      if (err.code === 'ENOENT') return null
      throw err
    })
    if (text === null) return { marks: EMPTY, damaged: false }
    try {
      const marks = readMarks(JSON.parse(text))
      return marks ? { marks, damaged: false } : { marks: EMPTY, damaged: true }
    } catch {
      return { marks: EMPTY, damaged: true }
    }
  }

  const load = async (): Promise<Marks> => (await read()).marks

  const merge = (incoming: Marks): Promise<Marks> => {
    const run = async () => {
      const { marks: current, damaged } = await read()
      const next = mergeMarks(current, incoming)
      if (!damaged && JSON.stringify(next) === JSON.stringify(current)) return current
      await mkdir(dir, { recursive: true, mode: 0o700 })
      if (damaged) await rename(file, `${file}.damaged`)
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
