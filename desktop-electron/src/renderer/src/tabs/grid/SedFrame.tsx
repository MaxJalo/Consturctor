import { useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { api } from '../../api/client'
import { usePageSearchOptional } from '../../layout/pageSearchContext'
import { sedGroupLabel, type SedHostSection } from './sedSections'
import './sedFrame.css'

const SED_REFRESH_EVENT = 'orch-sed-refresh'
const SED_GUIDE_EVENT = 'orch-sed-guide'

export function requestSedRefresh(): void {
  window.dispatchEvent(new Event(SED_REFRESH_EVENT))
}

export function requestSedGuide(): void {
  window.dispatchEvent(new Event(SED_GUIDE_EVENT))
}

export function SedRefreshButton(): React.JSX.Element {
  return (
    <button
      type="button"
      className="sed-host-btn spec-header-action-compact docflow-refresh-btn"
      title="Обновить страницу СЭД"
      onClick={requestSedRefresh}
    >
      <RefreshCw size={14} aria-hidden />
      Обновить
    </button>
  )
}

type Phase = 'loading' | 'ready' | 'error'

export function SedFrame({
  path,
  onRoute,
  onSections,
  followPageSearch = false,
  openDocumentId = ''
}: {
  path: string
  onRoute?: (path: string) => void
  onSections?: (sections: SedHostSection[]) => void
  followPageSearch?: boolean
  openDocumentId?: string
}): React.JSX.Element {
  const frameRef = useRef<HTMLIFrameElement>(null)
  const tokenRef = useRef('')
  const originRef = useRef('')
  const pathRef = useRef(path)
  const sentPath = useRef('')
  const readyRef = useRef(false)
  const onRouteRef = useRef(onRoute)
  const onSectionsRef = useRef(onSections)
  onRouteRef.current = onRoute
  onSectionsRef.current = onSections
  const pageSearch = usePageSearchOptional()
  const [phase, setPhase] = useState<Phase>('loading')
  const [detail, setDetail] = useState('Подключаем СЭД…')
  const [webUrl, setWebUrl] = useState('')
  const [booted, setBooted] = useState(false)

  pathRef.current = path

  function post(kind: 'init' | 'navigate'): void {
    const frame = frameRef.current?.contentWindow
    const origin = originRef.current
    const token = tokenRef.current
    if (!frame || !origin || !token) return
    const next = pathRef.current
    sentPath.current = next
    if (kind === 'init') {
      frame.postMessage(
        { type: 'sed:init', token, clientMode: 'embed', host: 'orchestrator', path: next },
        origin
      )
      return
    }
    frame.postMessage({ type: 'sed:navigate', path: next }, origin)
  }

  useEffect(() => {
    let gone = false
    const onMessage = (event: MessageEvent): void => {
      if (originRef.current && event.origin !== originRef.current) return
      const data = event.data as {
        type?: string
        path?: string
        sections?: SedHostSection[]
        filename?: string
        bytes?: Uint8Array
      } | null
      if (!data?.type) return
      if (data.type === 'sed:save-file' && data.filename && data.bytes) {
        const bytes = data.bytes instanceof Uint8Array ? data.bytes : new Uint8Array(data.bytes)
        let binary = ''
        for (let i = 0; i < bytes.length; i += 0x8000) {
          binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
        }
        void window.api.saveToDownloads({ filename: data.filename, base64: btoa(binary) })
      }
      if (data.type === 'sed:sections' && Array.isArray(data.sections)) {
        onSectionsRef.current?.(
          data.sections.filter((item) => item && item.path && item.label && item.group)
        )
      }
      if (data.type === 'sed:ready') {
        readyRef.current = true
        setPhase('ready')
        // Init may have captured an older path. Force one navigate to the path the host wants now.
        sentPath.current = ''
        setBooted(true)
      }
      if (data.type === 'sed:route-changed' && data.path) {
        sentPath.current = data.path
        onRouteRef.current?.(data.path)
      }
    }
    const onRefresh = (): void => {
      const frame = frameRef.current
      if (frame?.src) frame.src = frame.src
    }
    const onGuide = (): void => {
      const frame = frameRef.current?.contentWindow
      const origin = originRef.current
      if (!frame || !origin) return
      frame.postMessage({ type: 'sed:guide' }, origin)
    }
    window.addEventListener('message', onMessage)
    window.addEventListener(SED_REFRESH_EVENT, onRefresh)
    window.addEventListener(SED_GUIDE_EVENT, onGuide)
    let attempts = 0
    const retry = window.setInterval(() => {
      if (readyRef.current) {
        window.clearInterval(retry)
        return
      }
      if (!frameRef.current || !tokenRef.current) return
      attempts += 1
      post('init')
      if (attempts >= 4) window.clearInterval(retry)
    }, 1200)
    const openSed = (rawUrl: string, token: string): void => {
      const url = rawUrl.replace(/\/home$/, '').replace(/\/+$/, '')
      if (!url) {
        setPhase('error')
        setDetail('Не удалось подключить СЭД.')
        return
      }
      let allowed = false
      try {
        const parsed = new URL(url)
        const host = parsed.hostname.toLowerCase()
        const local = host === '127.0.0.1' || host === 'localhost' || host === 'ok6'
        allowed =
          local &&
          (parsed.protocol === 'https:' ||
            (parsed.protocol === 'http:' && (parsed.port === '8010' || parsed.port === '8000')))
      } catch {
        allowed = false
      }
      if (!allowed) {
        setPhase('error')
        setDetail('СЭД открывается только с локального адреса.')
        return
      }
      tokenRef.current = token
      originRef.current = new URL(url).origin
      setWebUrl(`${url}/?host=orchestrator&embed=2&client=embed`)
      if (!token) setDetail('Войдите в СЭД в этом окне.')
    }
    void api
      .sedSession()
      .then((session) => {
        if (gone) return
        openSed(String(session.web_url || ''), String(session.access_token || ''))
      })
      .catch(() => {
        if (gone) return
        setPhase('error')
        setDetail('Не удалось подключить СЭД.')
      })
    return () => {
      gone = true
      window.clearInterval(retry)
      window.removeEventListener('message', onMessage)
      window.removeEventListener(SED_REFRESH_EVENT, onRefresh)
      window.removeEventListener(SED_GUIDE_EVENT, onGuide)
    }
  }, [])

  useEffect(() => {
    if (!booted) return
    if (sentPath.current === path) return
    post('navigate')
  }, [path, booted])

  useEffect(() => {
    if (!openDocumentId || phase !== 'ready') return
    const frame = frameRef.current?.contentWindow
    const origin = originRef.current
    if (!frame || !origin) return
    frame.postMessage({ type: 'sed:open-document', documentId: openDocumentId }, origin)
  }, [openDocumentId, phase])

  useEffect(() => {
    if (!followPageSearch || !pageSearch) return
    const query = pageSearch.query.trim()
    const timer = window.setTimeout(() => {
      const frame = frameRef.current?.contentWindow
      const origin = originRef.current
      if (!frame || !origin || !readyRef.current) return
      frame.postMessage({ type: 'sed:search', query }, origin)
    }, 450)
    return () => window.clearTimeout(timer)
  }, [followPageSearch, pageSearch?.query])

  return (
    <div className="sed-host">
      {!webUrl || phase === 'error' ? <p className="sed-host-status">{detail}</p> : null}
      {webUrl && phase !== 'error' ? (
        <iframe ref={frameRef} title="СЭД" src={webUrl} onLoad={() => post('init')} />
      ) : null}
    </div>
  )
}

export function SedProcessSettings(): React.JSX.Element {
  const fallback: SedHostSection[] = [
    { path: '/profile', label: 'Заместительства и профиль', group: 'processes' }
  ]
  const [remote, setRemote] = useState<SedHostSection[] | null>(null)
  const pages = (remote ?? fallback).filter((item) => item.group === 'processes')
  const [path, setPath] = useState(fallback[0]?.path || '/profile')
  const current = pages.find((item) => item.path === path) ?? pages[0]
  return (
    <div className="set-body set-body-visual sed-process-settings">
      <header className="set-head">
        <div>
          <h1 className="page-title">Процессы СЭД</h1>
          <p className="set-sub">{pages.map((item) => item.label).join(', ') || sedGroupLabel('processes')}</p>
        </div>
      </header>
      <div className="sed-process-switch" role="tablist" aria-label="Процессы СЭД">
        {pages.map((item) => (
          <button
            key={item.path}
            type="button"
            role="tab"
            aria-selected={current?.path === item.path}
            className={current?.path === item.path ? 'is-active' : ''}
            onClick={() => setPath(item.path)}
          >
            {item.label}
          </button>
        ))}
      </div>
      <SedFrame path={current?.path || '/profile'} onSections={setRemote} />
    </div>
  )
}
