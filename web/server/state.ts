import { lstatSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { mintToken } from './auth.js'

export interface ServerState {
  pid: number
  port: number
  token: string
  version: string
}

export function writeState(dir: string, state: ServerState): void {
  mkdirSync(dir, { recursive: true })
  const file = path.join(dir, 'state.json')
  const tmp = `${file}.tmp`
  writeFileSync(tmp, JSON.stringify(state), { mode: 0o600 })
  renameSync(tmp, file)
}

export function removeState(dir: string, ownPid: number): void {
  const file = path.join(dir, 'state.json')
  let recordedPid: number | null = null
  try {
    recordedPid = (JSON.parse(readFileSync(file, 'utf8')) as { pid?: number }).pid ?? null
  } catch {
    recordedPid = null
  }
  if (recordedPid === null || recordedPid === ownPid) rmSync(file, { force: true })
}

export const TOKEN_MAX_AGE_MS = 30 * 24 * 3600 * 1000

function readKeptToken(file: string, now: number): string | null {
  try {
    const info = lstatSync(file)
    if (!info.isFile() || (info.mode & 0o077) !== 0) return null
    if (typeof process.getuid === 'function' && info.uid !== process.getuid()) return null
    const { token, minted } = JSON.parse(readFileSync(file, 'utf8')) as { token?: unknown; minted?: unknown }
    if (typeof token !== 'string' || !/^[0-9a-f]{64}$/.test(token)) return null
    if (typeof minted !== 'number' || minted > now || now - minted >= TOKEN_MAX_AGE_MS) return null
    return token
  } catch {
    return null
  }
}

export function keptToken(dir: string): string {
  const now = Date.now()
  const file = path.join(dir, 'token.json')
  const kept = readKeptToken(file, now)
  if (kept) return kept
  const token = mintToken()
  mkdirSync(dir, { recursive: true, mode: 0o700 })
  const tmp = `${file}.${process.pid}.tmp`
  rmSync(tmp, { force: true })
  writeFileSync(tmp, JSON.stringify({ token, minted: now }), { mode: 0o600, flag: 'wx' })
  renameSync(tmp, file)
  return token
}
