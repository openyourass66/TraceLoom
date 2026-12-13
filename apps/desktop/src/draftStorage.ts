// Drafts are local to the WebView profile and separate from saved entries.
// Every value is encrypted for the current Windows user with DPAPI before it
// is written to IndexedDB. Legacy plaintext records are migrated on read.
import { invoke } from '@tauri-apps/api/core'

const ENCRYPTED_FORMAT = 'zhiji-draft-dpapi'
const ENCRYPTED_VERSION = 1

interface EncryptedDraftRecord {
  format: typeof ENCRYPTED_FORMAT
  version: number
  ciphertext: string
}

type StoredDraft<T> = T | EncryptedDraftRecord

export function createDraftStorage<T>() {
  let database: Promise<IDBDatabase> | undefined
  let previous: Promise<unknown> = Promise.resolve()

  function open(): Promise<IDBDatabase> {
    database ??= new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('zhiji-drafts', 1)
      request.onupgradeneeded = () => request.result.createObjectStore('drafts')
      request.onerror = () => reject(request.error)
      request.onsuccess = () => {
        const connection = request.result
        connection.onversionchange = () => {
          connection.close()
          database = undefined
        }
        resolve(connection)
      }
    }).catch((error: unknown) => {
      database = undefined
      throw error
    })
    return database
  }

  function transaction<R>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest<R>): Promise<R> {
    return open().then((connection) => new Promise<R>((resolve, reject) => {
      const draftTransaction = connection.transaction('drafts', mode, { durability: 'strict' })
      draftTransaction.onabort = () => reject(draftTransaction.error)
      const request = action(draftTransaction.objectStore('drafts'))
      draftTransaction.oncomplete = () => resolve(request.result)
    }))
  }

  // All reads, writes and migrations run one at a time. Transactions are only
  // opened after awaits finish, never held across them.
  function enqueue<R>(task: () => Promise<R>): Promise<R> {
    const next = previous.then(task)
    previous = next.catch(() => undefined)
    return next
  }

  async function putEncrypted(key: string, text: string): Promise<void> {
    const ciphertext = await invoke<string>('protect_draft', { key, text })
    if (typeof ciphertext !== 'string' || !ciphertext) throw new Error('DRAFT_PROTECT_FAILED')
    const record: EncryptedDraftRecord = { format: ENCRYPTED_FORMAT, version: ENCRYPTED_VERSION, ciphertext }
    await transaction('readwrite', store => store.put(record, key))
  }

  async function readStored(key: string): Promise<T | undefined> {
    const stored = await transaction<StoredDraft<T> | undefined>('readonly', store => store.get(key))
    if (stored === undefined) return undefined
    if (!stored || typeof stored !== 'object') throw new Error('DRAFT_FORMAT_INVALID')
    if ('format' in stored || 'ciphertext' in stored) {
      const record = stored as EncryptedDraftRecord
      if (record.format !== ENCRYPTED_FORMAT || record.version !== ENCRYPTED_VERSION ||
          typeof record.ciphertext !== 'string' || !record.ciphertext) {
        throw new Error('DRAFT_FORMAT_INVALID')
      }
      const text = await invoke<string>('unprotect_draft', { key, text: record.ciphertext })
      return JSON.parse(text) as T
    }
    // Do not replace an unrecognized record during legacy migration.
    if (!('draft' in stored && 'baseline' in stored)) throw new Error('DRAFT_FORMAT_INVALID')
    await putEncrypted(key, JSON.stringify(stored))
    return stored as T
  }

  return {
    read: (key: string): Promise<T | undefined> => enqueue(() => readStored(key)),
    async write(key: string, value: T | undefined): Promise<void> {
      if (value === undefined) {
        await enqueue(() => transaction('readwrite', store => store.delete(key)))
        return
      }
      // Snapshot before waiting for earlier writes. Vue may mutate the draft in place.
      const text = JSON.stringify(value)
      if (text === undefined) throw new Error('DRAFT_FORMAT_INVALID')
      await enqueue(() => putEncrypted(key, text))
    },
  }
}
