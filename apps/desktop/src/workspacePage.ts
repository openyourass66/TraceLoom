import { onBeforeUnmount, shallowRef } from 'vue'

// Top-level workspaces keep their native close/cancel events. Nested pickers stay modal.
export const workspacePage = shallowRef<{ id: string; dialog: HTMLDialogElement } | null>(null)

export function useWorkspacePage(id: string) {
  let owned: HTMLDialogElement | null = null
  function release() {
    if (workspacePage.value?.dialog === owned) workspacePage.value = null
    owned = null
  }
  onBeforeUnmount(release)
  return (dialog: HTMLDialogElement | null | undefined) => {
    if (!dialog || dialog.open) return
    if (workspacePage.value || document.querySelector('dialog:modal')) {
      dialog.showModal()
      return
    }
    owned = dialog
    dialog.classList.add('workspace-page')
    dialog.addEventListener('close', release, { once: true })
    workspacePage.value = { id, dialog }
    dialog.show()
  }
}

export async function leaveWorkspacePage(): Promise<boolean> {
  const page = workspacePage.value
  if (!page) return true
  if (!page.dialog.open || !page.dialog.dispatchEvent(new Event('cancel', { cancelable: true }))) return false
  await new Promise<void>(resolve => {
    page.dialog.addEventListener('close', () => resolve(), { once: true })
    page.dialog.close()
  })
  return true
}
