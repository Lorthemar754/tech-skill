# Markup fixes: JSON-LD examples and documentation

Used by the conclusion (technical fixes block) of the audit for checklist items 3.32-3.44.
Every fix gives one example built for a real URL of the audited site and the
documentation links below. Fill the example from values the audit saw on
that page (title, H1, canonical, og:image, breadcrumb trail, price); when a
value was not observed, leave the property out and name it in the text
instead of writing a placeholder. Absolute URLs, ISO 8601 dates,
`"@context": "https://schema.org"`. For product and ItemList templates,
`../../../schema/templates.json` holds fuller examples.

Never suggest HowTo. Do not suggest adding FAQPage, SearchAction or
SiteNavigationElement for a SERP benefit: no Google feature uses them.

Validate every example: [Rich Results Test](https://search.google.com/test/rich-results),
[Schema Markup Validator](https://validator.schema.org/). General guide:
[Intro to structured data](https://developers.google.com/search/docs/appearance/structured-data/intro-structured-data).

## 3.33 Organization (homepage)

Docs: [Organization](https://developers.google.com/search/docs/appearance/structured-data/organization),
[schema.org/Organization](https://schema.org/Organization). A shop with a
physical showroom may use a LocalBusiness subtype:
[Local business](https://developers.google.com/search/docs/appearance/structured-data/local-business).

```json
{
  "@context": "https://schema.org",
  "@type": "Organization",
  "@id": "https://example.com/#organization",
  "name": "Example",
  "url": "https://example.com/",
  "logo": "https://example.com/img/logo.png",
  "sameAs": ["https://www.facebook.com/example", "https://www.instagram.com/example"],
  "contactPoint": {"@type": "ContactPoint", "telephone": "+380441234567", "contactType": "customer service"}
}
```

## 3.34 WebSite (homepage only)

Docs: [Site names](https://developers.google.com/search/docs/appearance/site-names),
[schema.org/WebSite](https://schema.org/WebSite).

```json
{
  "@context": "https://schema.org",
  "@type": "WebSite",
  "@id": "https://example.com/#website",
  "name": "Example",
  "url": "https://example.com/",
  "publisher": {"@id": "https://example.com/#organization"}
}
```

## SearchAction inside 3.34 WebSite (optional)

Only fix a broken one (`target` without the `{search_term_string}`
placeholder). Docs: [schema.org/SearchAction](https://schema.org/SearchAction).
Google retired the sitelinks search box in November 2024.

```json
"potentialAction": {
  "@type": "SearchAction",
  "target": {"@type": "EntryPoint", "urlTemplate": "https://example.com/search/?q={search_term_string}"},
  "query-input": "required name=search_term_string"
}
```

## 3.35 WebPage and subtypes (About, Contact, Delivery...)

Docs: [schema.org/WebPage](https://schema.org/WebPage),
[AboutPage](https://schema.org/AboutPage), [ContactPage](https://schema.org/ContactPage).

```json
{
  "@context": "https://schema.org",
  "@type": "AboutPage",
  "name": "About us",
  "url": "https://example.com/about/",
  "isPartOf": {"@id": "https://example.com/#website"},
  "about": {"@id": "https://example.com/#organization"}
}
```

## 3.36 BreadcrumbList (every inner page)

Docs: [Breadcrumb](https://developers.google.com/search/docs/appearance/structured-data/breadcrumb).
Positions 1..n, every item except the last has `item`.

```json
{
  "@context": "https://schema.org",
  "@type": "BreadcrumbList",
  "itemListElement": [
    {"@type": "ListItem", "position": 1, "name": "Home", "item": "https://example.com/"},
    {"@type": "ListItem", "position": 2, "name": "Parts", "item": "https://example.com/parts/"},
    {"@type": "ListItem", "position": 3, "name": "Brakes"}
  ]
}
```

## 3.37 CollectionPage + ItemList (categories, pagination pages)

Docs: [schema.org/CollectionPage](https://schema.org/CollectionPage),
[schema.org/ItemList](https://schema.org/ItemList),
[Carousel (ItemList)](https://developers.google.com/search/docs/appearance/structured-data/carousel).
The list holds the items shown on that page, page 2 lists page 2's items.

```json
{
  "@context": "https://schema.org",
  "@type": "CollectionPage",
  "name": "Brakes",
  "url": "https://example.com/parts/brakes/",
  "mainEntity": {
    "@type": "ItemList",
    "numberOfItems": 2,
    "itemListElement": [
      {"@type": "ListItem", "position": 1, "url": "https://example.com/parts/brakes/pad-1/"},
      {"@type": "ListItem", "position": 2, "url": "https://example.com/parts/brakes/disc-2/"}
    ]
  }
}
```

## 3.38 ImageObject

Usually nested in `Product.image`, `Article.image` or `Organization.logo`.
Docs: [Image metadata](https://developers.google.com/search/docs/appearance/structured-data/image-license-metadata),
[schema.org/ImageObject](https://schema.org/ImageObject).

```json
"image": {"@type": "ImageObject", "contentUrl": "https://example.com/img/pad-1.jpg",
          "width": 1200, "height": 900, "caption": "Brake pad 1"}
```

## 3.39 Product + Offer + AggregateRating + Review

Docs: [Product snippet](https://developers.google.com/search/docs/appearance/structured-data/product-snippet),
[Merchant listing](https://developers.google.com/search/docs/appearance/structured-data/merchant-listing),
[Review snippet](https://developers.google.com/search/docs/appearance/structured-data/review-snippet).
Rating and reviews only when the page shows real customer reviews.

```json
{
  "@context": "https://schema.org",
  "@type": "Product",
  "name": "Brake pad 1",
  "image": ["https://example.com/img/pad-1.jpg"],
  "description": "Front brake pad for ...",
  "sku": "BP-1",
  "brand": {"@type": "Brand", "name": "Example"},
  "offers": {
    "@type": "Offer",
    "url": "https://example.com/parts/brakes/pad-1/",
    "price": "1250.00",
    "priceCurrency": "UAH",
    "availability": "https://schema.org/InStock",
    "itemCondition": "https://schema.org/NewCondition"
  },
  "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.8", "reviewCount": "12"},
  "review": [{"@type": "Review", "author": {"@type": "Person", "name": "Olena"},
              "reviewRating": {"@type": "Rating", "ratingValue": "5"}, "reviewBody": "..."}]
}
```

## FAQPage (reported inside 3.32)

Info only: no rich result since 2026-05-07. Keep existing markup valid; do
not write a fix that adds it.

## 3.40 Article / BlogPosting, 3.41 Person author

Docs: [Article](https://developers.google.com/search/docs/appearance/structured-data/article),
[schema.org/Person](https://schema.org/Person),
[ProfilePage](https://developers.google.com/search/docs/appearance/structured-data/profile-page).

```json
{
  "@context": "https://schema.org",
  "@type": "BlogPosting",
  "headline": "How to choose brake pads",
  "image": ["https://example.com/img/blog/pads.jpg"],
  "datePublished": "2026-03-10T09:00:00+02:00",
  "dateModified": "2026-04-02T12:00:00+03:00",
  "author": {"@type": "Person", "name": "Ivan Petrenko", "url": "https://example.com/authors/ivan-petrenko/"},
  "publisher": {"@id": "https://example.com/#organization"},
  "mainEntityOfPage": "https://example.com/blog/how-to-choose-brake-pads/"
}
```

## 3.43 Open Graph, 3.44 Twitter Cards

Docs: [The Open Graph protocol](https://ogp.me/),
[X Cards markup](https://developer.x.com/en/docs/x-for-websites/cards/overview/markup).
`og:image` absolute, at least 1200x630 for large previews.

```html
<meta property="og:type" content="website">
<meta property="og:title" content="Brake pads for Tesla Model 3">
<meta property="og:description" content="...">
<meta property="og:url" content="https://example.com/parts/brakes/">
<meta property="og:image" content="https://example.com/img/og/brakes.jpg">
<meta name="twitter:card" content="summary_large_image">
```
