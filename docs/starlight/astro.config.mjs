import { fileURLToPath } from 'node:url';
import starlight from '@astrojs/starlight';
import { defineConfig } from 'astro/config';

export default defineConfig({
  site: process.env.DOCS_SITE || undefined,
  base: process.env.DOCS_BASE_PATH || '/',
  trailingSlash: 'always',
  vite: {
    server: {
      fs: {
        allow: [fileURLToPath(new URL('../', import.meta.url))],
      },
    },
  },
  integrations: [
    starlight({
      title: 'BormoStats',
      favicon: '/favicon.png',
      logo: {
        src: '../images/logo.png',
      },
      defaultLocale: 'root',
      locales: {
        root: { label: 'Русский', lang: 'ru' },
        en: { label: 'English', lang: 'en' },
      },
      social: [
        {
          icon: 'github',
          label: 'GitHub',
          href: 'https://github.com/Bormotoon/BormoStats',
        },
      ],
      editLink: {
        baseUrl: 'https://github.com/Bormotoon/BormoStats/edit/main/docs/starlight/',
      },
      lastUpdated: true,
      customCss: ['./src/styles/theme.css'],
      sidebar: [
        {
          label: 'Первые шаги',
          translations: { en: 'Getting Started' },
          items: [
            { slug: 'getting-started' },
            { slug: 'connect-marketplaces' },
            { slug: 'bormosklad' },
          ],
        },
        {
          label: 'Техническая документация',
          translations: { en: 'Technical Documentation' },
          items: [
            { slug: 'technical' },
            { slug: 'technical/architecture' },
            { slug: 'technical/deployment' },
            { slug: 'technical/api' },
            { slug: 'technical/integrations' },
            { slug: 'technical/marketplaces' },
            { slug: 'technical/sync' },
            { slug: 'technical/data-model' },
            { slug: 'technical/sales-reconciliation' },
            { slug: 'technical/security' },
            { slug: 'technical/operations' },
            { slug: 'technical/backup' },
            { slug: 'technical/development' },
          ],
        },
        {
          label: 'Работа с магазином',
          translations: { en: 'Seller Guides' },
          items: [
            { slug: 'dashboard' },
            { slug: 'finance' },
            { slug: 'inventory' },
            { slug: 'automation' },
          ],
        },
        {
          label: 'Помощь',
          translations: { en: 'Help' },
          items: [{ slug: 'troubleshooting' }],
        },
      ],
    }),
  ],
});
