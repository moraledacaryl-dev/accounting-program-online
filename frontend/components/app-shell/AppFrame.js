'use client';

import { usePathname } from 'next/navigation';
import { Suspense, useEffect, useLayoutEffect, useRef } from 'react';
import AccessibilityEnhancer from '../AccessibilityEnhancer';
import ExternalOwnershipBoundary from '../ExternalOwnershipBoundary';
import Header from '../Header';
import SectionNavigation from './SectionNavigation';
import RouteGuard from '../RouteGuard';
import Sidebar from '../Sidebar';
import { useAppShell } from './AppShellContext';

export default function AppFrame({ children }) {
  const pathname = usePathname();
  const { loaded, user } = useAppShell();
  const isAuthenticationRoute = pathname === '/login' || pathname === '/change-password' || user?.must_change_password;
  const contentRef = useRef(null);
  const positions = useRef(new Map());
  const previousPath = useRef(pathname);
  const returning = useRef(false);
  const previousUser = useRef(null);

  useEffect(() => {
    const back = () => { returning.current = true; };
    window.addEventListener('popstate', back);
    return () => window.removeEventListener('popstate', back);
  }, []);
  useLayoutEffect(() => {
    if (!contentRef.current) return;
    if (previousUser.current !== user?.id) positions.current.clear();
    previousUser.current = user?.id;
    contentRef.current.scrollTop = returning.current ? positions.current.get(pathname) || 0 : 0;
    returning.current = false;
    previousPath.current = pathname;
  }, [pathname, loaded, user?.id]);

  if (isAuthenticationRoute) {
    return (
      <div className="auth-frame">
        <a className="skip-link" href="#main-content">Skip to sign in</a>
        <div id="main-content" className="auth-main" role="main" tabIndex="-1">
          <RouteGuard>{children}</RouteGuard>
        </div>
      </div>
    );
  }

  // Reception is a direct-entry, independently authorized scoped surface.
  // Keep the standard authentication guard, but do not offer Accounting's
  // general navigation or header actions from this workflow.
  if (['/reception-transactions','/breakfast-planning','/daily-cash-entry','/cash-custody'].includes(pathname) || (pathname === '/reception-payments' && user?.role !== 'owner')) {
    return (
      <>
        <AccessibilityEnhancer />
        <a className="skip-link" href="#main-content">Skip to main content</a>
        <main id="main-content" className="main" data-route={pathname} tabIndex="-1">
          <RouteGuard>{children}</RouteGuard>
        </main>
      </>
    );
  }

  if (!loaded || !user) {
    return (
      <main id="main-content" className="main" tabIndex="-1">
        <RouteGuard>{children}</RouteGuard>
      </main>
    );
  }

  return (
    <>
      <AccessibilityEnhancer />
      <a className="skip-link" href="#main-content">Skip to main content</a>
      <div className="app-shell">
        <Suspense fallback={null}><Sidebar /></Suspense>
        <div className="main-shell">
          <Header />
          <Suspense fallback={null}><SectionNavigation /></Suspense>
          <div className="shell-content" ref={contentRef} onScroll={event => positions.current.set(previousPath.current, event.currentTarget.scrollTop)}>
            <main id="main-content" className="main" data-route={pathname} tabIndex="-1">
              <RouteGuard>
                <ExternalOwnershipBoundary>{children}</ExternalOwnershipBoundary>
              </RouteGuard>
            </main>
          </div>
        </div>
      </div>
    </>
  );
}
