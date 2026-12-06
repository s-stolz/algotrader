import {
  createWebHistory,
  createRouter,
  type RouteRecordRaw,
} from 'vue-router';

import ChartWorkspaceRoute from '@/views/ChartWorkspaceRoute.vue';
import BacktestWorkspaceRoute from '@/views/BacktestWorkspaceRoute.vue';

import { isDrawerVariant } from '@/views/live-account-prototype/variants';

const routes: RouteRecordRaw[] = [
  { path: '/', component: ChartWorkspaceRoute },
  { path: '/backtests', component: BacktestWorkspaceRoute },
  { path: '/backtests/:id', component: BacktestWorkspaceRoute },
  { path: '/:pathMatch(.*)*', redirect: '/' },
];

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
});

if (import.meta.env.DEV) {
  router.beforeEach((to, from) => {
    if (to.query.variant === undefined && isDrawerVariant(from.query.variant)) {
      return {
        path: to.path,
        hash: to.hash,
        query: { ...to.query, variant: from.query.variant },
      };
    }
  });
}

export default router;
