import { OrchSlotMain } from '../../layout/GridSlots'
import { KnowledgeAccessPrompt } from './KnowledgeAccessPrompt'
import { TodayNewsCards } from './TodayNewsCards'

/** Новости и предложения доступа к базе знаний, которые раньше стояли на «Сегодня». */
export function ChangesTab(): React.JSX.Element {
  return (
    <OrchSlotMain spanAll heavyEmbed>
      <div className="ht-changes">
        <section className="ht-changes-block" aria-labelledby="changes-news">
          <h2 id="changes-news">Новости</h2>
          <TodayNewsCards showEmpty />
        </section>
        <section className="ht-changes-block" aria-labelledby="changes-access">
          <h2 id="changes-access">Доступ к базе знаний</h2>
          <KnowledgeAccessPrompt showEmpty />
        </section>
      </div>
    </OrchSlotMain>
  )
}
