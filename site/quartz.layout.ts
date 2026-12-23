import { PageLayout, SharedLayout } from "./quartz/cfg"
import * as Component from "./quartz/components"

const hasContentH1 = (page: any) =>
  Boolean(
    page.tree?.children?.some((node: any) => node.type === "element" && node.tagName === "h1"),
  )

// components shared across all pages
export const sharedPageComponents: SharedLayout = {
  head: Component.Head(),
  header: [],
  afterBody: [Component.GrafanaEmbeds(), Component.ContactForm(), Component.ContactVerification()],
  footer: Component.Footer({
    links: {
      "Source code on GitHub": "https://github.com/jvallery/verdify-platform",
      "Verdify, the company": "https://www.verdify.ai/",
      "People and contact": "/start/contact",
    },
  }),
}

// components for pages that display a single page (e.g. a single note)
export const defaultContentPageLayout: PageLayout = {
  beforeBody: [
    Component.ConditionalRender({
      component: Component.ArticleTitle(),
      condition: (page) => !hasContentH1(page),
    }),
    Component.ContentMeta({ showDate: false }),
  ],
  left: [
    Component.PageTitle(),
    Component.MobileOnly(Component.Spacer()),
    Component.Flex({
      components: [
        {
          Component: Component.Search(),
          grow: true,
        },
        { Component: Component.Darkmode() },
        { Component: Component.ReaderMode() },
      ],
    }),
    Component.SiteNav(),
  ],
  right: [],
}

// Folder and tag pages are off (quartz.config.ts), but their emitters still import this name.
export const defaultListPageLayout = defaultContentPageLayout
