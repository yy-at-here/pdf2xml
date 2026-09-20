import type { Plugin } from 'vite'
import { createApiHandler } from './api'
import { listRunKeys, reviewRoot } from './paths'
import { killAllReproposeJobs } from './repropose'

/**
 * /api/* をローカルサーバに生やす（localhost 専用）。
 *
 * dev（vite）と preview（vite preview）の両方に登録する。片方だけだと
 * `npm run build && npm run preview` で動かない。
 * 登録はフック本体で行う（返り値の post-hook にすると Vite の SPA フォールバックより
 * 後ろに入り、index.html が返ってしまう）。
 */
let exitHookInstalled = false

export function reviewApiPlugin(): Plugin {
  const handler = createApiHandler()
  if (!exitHookInstalled) {
    exitHookInstalled = true
    // 保険: httpServer の 'close' が発火しない終了経路（強制終了など）向け。
    process.once('exit', killAllReproposeJobs)
  }
  return {
    name: 'pdf2xml-review-api',

    configResolved() {
      const runs = listRunKeys()
      // 起動時に対象が見えていないと原因調査が面倒なので、必ず出す
      console.log(`[reviewer] REVIEW_ROOT = ${reviewRoot()}`)
      console.log(`[reviewer] 実行ディレクトリ ${runs.length} 件: ${runs.join(', ') || '(なし)'}`)
    },

    configureServer(server) {
      server.middlewares.use('/api', handler)
      // dev サーバが閉じるとき（ctrl+C・テストの server.close()）に、
      // 実行中の repropose（claude -p の子プロセス）を止める。放置すると
      // ポートを閉じてもプロセスが残り、次の起動時にポートが埋まって見える。
      server.httpServer?.once('close', killAllReproposeJobs)
    },

    configurePreviewServer(server) {
      server.middlewares.use('/api', handler)
      server.httpServer?.once('close', killAllReproposeJobs)
    },
  }
}
