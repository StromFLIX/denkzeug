// Parent integration replaces the AgentsPane wrapper. Exercise the extracted
// provider UI independently until then; this is only a browser-test substitution.
export async function mountModelIntegrations (context) {
  await context.route('**/src/components/settings/AgentsPane.vue', route => route.fulfill({
    contentType: 'application/javascript',
    body: "import {h} from '/node_modules/.vite/deps/vue.js'; import ModelIntegrations from '/src/components/settings/ModelIntegrations.vue'; export default {render: () => h(ModelIntegrations)}"
  }))
}
