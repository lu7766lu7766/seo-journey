import { useUI } from '@/store/ui'

/**
 * The one system button of the game: a single 「選單」 button pinned to the stage's top-right corner (stage coordinates,
 * so it scales with the 16:9 stage), rendered by `VNStage` for every in-game screen. Screens never place their own
 * 狀態／選單／圖鑑 buttons — 社團狀態、圖鑑・相簿、存檔、讀檔、設定 all live inside the menu (`GameMenu`).
 *
 * Script-only quick controls (自動／快轉／紀錄／隱藏) sit on the dialogue box itself (`DialogueQuickBar`).
 * 「隱藏 (H)」 hides this button too on script / mini-game screens.
 *
 * Content panels of non-script screens keep the top 56px free for the button (`pt-14`).
 */

export type SystemBarMode = 'script' | 'sim' | 'minigame'

export function SystemBar({ mode }: { mode: SystemBarMode }) {
  const hidden = useUI((s) => s.hidden)
  const setOverlay = useUI((s) => s.setOverlay)

  if (mode !== 'sim' && hidden) return null

  return (
    <div
      className="absolute right-6 top-4 z-[35]"
      data-testid="system-bar"
      role="toolbar"
      aria-label="系統選單"
      onClick={(e) => e.stopPropagation()}
    >
      <button
        type="button"
        className="sys-menu-btn"
        data-testid="sys-menu"
        aria-haspopup="dialog"
        title="選單（Esc）：社團狀態・存檔・讀檔・圖鑑・設定"
        onClick={(e) => {
          e.stopPropagation()
          setOverlay('menu')
        }}
      >
        <span className="sys-menu-icon" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span className="sys-menu-label">選單</span>
        <kbd className="sys-menu-kbd" aria-hidden="true">Esc</kbd>
      </button>
    </div>
  )
}
