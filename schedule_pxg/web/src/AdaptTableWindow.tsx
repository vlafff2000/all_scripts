import { useEffect, useRef, useState } from 'react'
import { requestSecondWindow } from '../../../pxg_core/web-ui/windows'
import { AdaptTable, TABLE_TITLE, type AdaptTableData, type TableAction } from './AdaptTables'

type TableMessage =
  | { type: 'ready' }
  | { type: 'data'; data: AdaptTableData }
  | { type: 'action'; action: TableAction }
  | { type: 'closed' }

const tableChannel = (id: string) => new BroadcastChannel('sched.adapt.table.' + id)

export function AdaptTableWindow({ data, onAction }: { data: AdaptTableData; onAction: (action: TableAction) => void }) {
  const title = TABLE_TITLE[data.kind]
  const [error, setError] = useState('')
  const id = useRef('')
  const channel = useRef<BroadcastChannel | null>(null)
  const latest = useRef({ data, onAction })
  latest.current = { data, onAction }

  useEffect(() => () => {
    channel.current?.postMessage({ type: 'closed' } satisfies TableMessage)
    channel.current?.close()
    channel.current = null
  }, [])
  useEffect(() => {
    channel.current?.postMessage({ type: 'data', data } satisfies TableMessage)
  }, [data])

  const detach = async () => {
    setError('')
    if (typeof BroadcastChannel === 'undefined') {
      setError('В этом браузере недоступна синхронизация окон. Таблица доступна ниже.')
      return
    }
    if (!channel.current) {
      id.current = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')
      const ch = tableChannel(id.current)
      channel.current = ch
      ch.onmessage = ({ data: message }: MessageEvent<TableMessage>) => {
        if (message.type === 'ready') ch.postMessage({ type: 'data', data: latest.current.data } satisfies TableMessage)
        if (message.type === 'action') latest.current.onAction(message.action)
      }
    }

    const hash = '/adapt-table/' + id.current
    if ('pywebview' in window) {
      if (!await requestSecondWindow(hash)) setError('ГДМ не смог открыть второе окно. Таблица доступна ниже.')
      return
    }
    const url = new URL(window.location.href)
    url.hash = hash
    if (!window.open(url.href, 'sched-adapt-table-' + id.current, 'popup=yes,width=1250,height=820')) {
      setError('Браузер заблокировал отдельное окно. Разрешите всплывающие окна для ГДМ.')
    }
  }

  return <div className="adapt-table-window">
    <button type="button" onClick={() => void detach()}>Открыть в отдельном окне · {title}</button>
    {error && <p className="note warn" role="status">{error}</p>}
    <h3>{title}</h3>
    <AdaptTable data={data} send={onAction} />
  </div>
}

export function DetachedAdaptTable({ id }: { id: string }) {
  const [data, setData] = useState<AdaptTableData | null>(null)
  const [status, setStatus] = useState('Загружаю таблицу…')
  const channel = useRef<BroadcastChannel | null>(null)

  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') {
      setStatus('В этом браузере недоступна синхронизация окон.')
      return
    }
    const ch = tableChannel(id)
    channel.current = ch
    const timer = window.setTimeout(() => setStatus('Откройте таблицу из раздела «Адаптация по ГДИ» и оставьте основное окно открытым.'), 4000)
    ch.onmessage = ({ data: message }: MessageEvent<TableMessage>) => {
      window.clearTimeout(timer)
      if (message.type === 'data') setData(message.data)
      if (message.type === 'closed') {
        setData(null)
        setStatus('Исходная таблица закрыта. Откройте её снова из раздела «Адаптация по ГДИ».')
      }
    }
    ch.postMessage({ type: 'ready' } satisfies TableMessage)
    return () => { window.clearTimeout(timer); ch.close(); channel.current = null }
  }, [id])

  const title = data ? TABLE_TITLE[data.kind] : 'Таблица ГДИ'
  useEffect(() => { document.title = title + ' · ГДМ' }, [title])

  return <main className="workspace">
    <h1>{title}</h1>
    {data ? <AdaptTable data={data} detached send={action => channel.current?.postMessage({ type: 'action', action } satisfies TableMessage)} /> :
      <p className="note" role="status">{status}</p>}
  </main>
}
