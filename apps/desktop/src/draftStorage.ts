// Drafts are local to the WebView profile and separate from saved entries.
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

  function execute<R>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest<R>): Promise<R> {
    const next = previous.then(async () => {
      const connection = await open()
      return new Promise<R>((resolve, reject) => {
        const transaction = connection.transaction('drafts', mode, { durability: 'strict' })
        transaction.onabort = () => reject(transaction.error)
        const request = action(transaction.objectStore('drafts'))
        transaction.oncomplete = () => resolve(request.result)
      })
    })
    previous = next.catch(() => undefined)
    return next
  }

  return {
    read: (key: string): Promise<T | undefined> => execute('readonly', (store) => store.get(key)),
    async write(key: string, value: T | undefined): Promise<void> {
      if (value === undefined) await execute('readwrite', (store) => store.delete(key))
      else await execute('readwrite', (store) => store.put(value, key))
    },
  }
}
