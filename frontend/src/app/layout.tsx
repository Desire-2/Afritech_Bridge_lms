import type { Metadata } from 'next'
import { Geist, Geist_Mono } from 'next/font/google'
import './globals.css'
import ClientLayout from '@/components/layout/ClientLayout'

// Never statically prerender app routes (including the special /_not-found
// route) at build time. Vercel's build workers were hitting the 60s prerender
// timeout on this auth-heavy app, so every route renders on demand instead.
export const dynamic = 'force-dynamic';

const geistSans = Geist({
  variable: '--font-geist-sans',
  subsets: ['latin']
})

const geistMono = Geist_Mono({
  variable: '--font-geist-mono',
  subsets: ['latin']
})

const SITE_URL = (process.env.NEXT_PUBLIC_SITE_URL || 'https://study.afritechbridge.online').replace(/\/$/, '')

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: {
    default: 'AfriTech Bridge — Instructor-led tech courses & career programs',
    template: '%s | AfriTech Bridge',
  },
  description:
    'AfriTech Bridge is an online learning platform for practical tech skills: instructor-led courses in software development, data, design and more — with flexible cohorts, scholarships and career support.',
  keywords: [
    'AfriTech Bridge',
    'online tech courses',
    'learn software development',
    'coding bootcamp',
    'data science course',
    'UI UX design course',
    'tech scholarships',
    'e-learning LMS',
  ],
  applicationName: 'AfriTech Bridge',
  alternates: { canonical: '/' },
  openGraph: {
    type: 'website',
    locale: 'en_US',
    siteName: 'AfriTech Bridge',
    title: 'AfriTech Bridge — Instructor-led tech courses & career programs',
    description:
      'Practical, instructor-led tech courses with flexible cohorts, scholarships and career support.',
    url: '/',
    images: [{ url: '/logo.jpg', alt: 'AfriTech Bridge' }],
  },
  twitter: {
    card: 'summary',
    title: 'AfriTech Bridge — Instructor-led tech courses & career programs',
    description:
      'Practical, instructor-led tech courses with flexible cohorts, scholarships and career support.',
    images: ['/logo.jpg'],
  },
  robots: { index: true, follow: true },
  icons: {
    icon: '/favicon.ico',
  },
}

export default function RootLayout({
  children
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en" className="dark" suppressHydrationWarning>
      <head>
        <script
          dangerouslySetInnerHTML={{
            __html: `
              (function() {
                try {
                  const html = document.documentElement;
                  html.removeAttribute('data-be-installed');
                  html.removeAttribute('foxified');
                } catch (e) {}
              })();
            `
          }}
        />
      </head>
      <body className={`${geistSans.variable} ${geistMono.variable} antialiased`} suppressHydrationWarning>
        {/*
          Maintenance is checked by MaintenanceModeWrapper on the client.
          Keeping the root layout free of backend fetches means a cold or
          unreachable API can never block SSR, page HTML, or the build.
        */}
        <ClientLayout maintenanceOn={false}>
          {children}
        </ClientLayout>
      </body>
    </html>
  )
}