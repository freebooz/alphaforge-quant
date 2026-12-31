import { defineAsyncComponent, h, type Component } from 'vue'
import PageLoadState from './PageLoadState.vue'

export function loadPage<T extends Component>(loader: () => Promise<{ default: T }>) {
  return defineAsyncComponent<T>({
    loader,
    delay: 300,
    timeout: 20000,
    loadingComponent: () => h(PageLoadState, { loading: true }),
    errorComponent: PageLoadState,
  })
}
