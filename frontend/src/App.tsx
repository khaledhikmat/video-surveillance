import React from 'react';
import { AppProvider, useApp } from './context/AppContext';
import { Layout } from './components/Layout';
import { DashboardPage } from './pages/DashboardPage';
import { ReviewsPage } from './pages/ReviewsPage';
import { CamerasPage } from './pages/CamerasPage';
import { AppliancesPage } from './pages/AppliancesPage';
import { DetectorsPage } from './pages/DetectorsPage';
import { WebhooksPage } from './pages/WebhooksPage';
import { NotificationsPage } from './pages/NotificationsPage';
import { TenantsPage } from './pages/TenantsPage';

const ActivePageRouter: React.FC = () => {
  const { activePage } = useApp();

  switch (activePage) {
    case 'dashboard':
      return <DashboardPage />;
    case 'reviews':
      return <ReviewsPage />;
    case 'cameras':
      return <CamerasPage />;
    case 'appliances':
      return <AppliancesPage />;
    case 'detectors':
      return <DetectorsPage />;
    case 'webhooks':
      return <WebhooksPage />;
    case 'notifications':
      return <NotificationsPage />;
    case 'tenants':
      return <TenantsPage />;
    default:
      return <DashboardPage />;
  }
};

export const App: React.FC = () => {
  return (
    <AppProvider>
      <Layout>
        <ActivePageRouter />
      </Layout>
    </AppProvider>
  );
};

export default App;
