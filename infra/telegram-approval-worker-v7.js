import {performanceTelegram} from './telegram-performance.js';
import {storyTelegram} from './telegram-story.js';
import {currentReview} from './telegram-review.js';
import {portfolioTelegram} from './telegram-portfolio.js';
import {portfolioReleaseReview} from './telegram-portfolio-release.js';
import { controlAccess } from './tayvoriq-control-access.js';
import v6 from './telegram-approval-worker-v6.js';
import { requestResearchTick, requestShortsTick } from './tayvoriq-research-clock.js';

/*
 * ZERO-COST TELEGRAM GOLDEN PATH
 *
 * Deliberately do not intercept approve_trend:<selection>:<trend> here.
 * Those callbacks must fall through the legacy chain to worker v2, which
 * dispatches tayvoriq_trend_approved inside the public control-plane repo.
 *
 * This keeps the user path simple:
 * trend list -> select -> approve -> public Golden Path -> Telegram review.
 *
 * The former V7 visual-mode/private-queue bridge is preserved in Git history
 * and in backup/pre-zero-cost-telegram-rollback-20260918.
 */
export default {
  async fetch(request, env) {
    return await portfolioReleaseReview(request, env) || await portfolioTelegram(request, env) || await currentReview(request, env)
      || await performanceTelegram(request, env) || await storyTelegram(request, env)
      || await controlAccess(request, env) || v6.fetch(request, env);
  },
  async scheduled(controller, env) {
    const results = await Promise.allSettled([
      requestResearchTick(controller.scheduledTime, env),
      requestShortsTick(controller.scheduledTime, env),
    ]);
    for (const result of results) if (result.status === 'rejected') throw result.reason;
  },
};
