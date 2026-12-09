import { useEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { api } from '../../api/client'
import { usePageSearchOptional } from '../../layout/pageSearchContext'
import { SED_PROCESS_SECTIONS, type SedSectionId } from './sedSections'
import './sedFrame.css'

const SED_REFRESH_EVENT = 'orch-sed-refresh'

export function requestSedRefresh(): void {
  window.dispatchEvent(new Event(SED_REFRESH_EVENT))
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
  followPageSearch = false,
  openDocumentId = ''
}: {
  path: string
  onRoute?: (path: string) => void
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
  onRouteRef.current = onRoute
  const pageSearch = usePageSearchOptional()
  const [phase, setPhase] = useState<Phase>('loading')
  const [detail, setDetail] = useState('Подключаем СЭД…')
  const [webUrl, setWebUrl] = useState('')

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
      const data = event.data as { type?: string; path?: string } | null
      if (!data?.type) return
      if (data.type === 'sed:ready') {
        readyRef.current = true
        setPhase('ready')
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
    window.addEventListener('message', onMessage)
    window.addEventListener(SED_REFRESH_EVENT, onRefresh)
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
    }
  }, [])

  useEffect(() => {
    if (!readyRef.current) return
    if (sentPath.current === path) return
    post('navigate')
  }, [path])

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
  const [section, setSection] = useState<SedSectionId>('profile')
  const current = SED_PROCESS_SECTIONS.find((item) => item.id === section) ?? SED_PROCESS_SECTIONS[0]
  return (
    <div className="set-body set-body-visual sed-process-settings">
      <header className="set-head">
        <div>
          <h1 className="page-title">Процессы СЭД</h1>
          <p className="set-sub">Заместительства и профиль, маршруты и права</p>
        </div>
      </header>
      <div className="sed-process-switch" role="tablist" aria-label="Процессы СЭД">
        {SED_PROCESS_SECTIONS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={section === item.id}
            className={section === item.id ? 'is-active' : ''}
            onClick={() => setSection(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>
      <SedFrame path={current.path} />
    </div>
  )
}
