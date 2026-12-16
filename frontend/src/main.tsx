import React from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { EtfPortfolioPage } from './pages/EtfPortfolioPage';
import './index.css';

const isStandaloneEtf = import.meta.env.VITE_STANDALONE_ETF === 'true';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isStandaloneEtf ? (
      <div className="standalone-etf-shell">
        <EtfPortfolioPage
          onOpenChart={(sym) => {
            window.open(`https://finance.yahoo.com/quote/${encodeURIComponent(sym)}`, '_blank', 'noopener,noreferrer');
          }}
        />
      </div>
    ) : (
      <App />
    )}
  </React.StrictMode>,
);
