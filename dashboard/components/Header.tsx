import React from 'react';

type Tab = 'leaderboard' | 'profile';

interface HeaderProps {
  activeTab: Tab;
  onTabChange: (tab: Tab) => void;
  userId: string | null;
  onLogin: (id: string) => void;
}

export default function Header({ activeTab, onTabChange, userId, onLogin }: HeaderProps) {
  const tabClass = (tab: Tab) =>
    `px-4 py-2 rounded-lg transition-colors ${
      activeTab === tab
        ? 'bg-r1z3-peach text-r1z3-dark'
        : 'text-r1z3-text hover:bg-r1z3-lavender'
    }`;

  return (
    <header className="bg-white shadow-sm border-b border-r1z3-matcha">
      <div className="container mx-auto px-4 py-4">
        <div className="flex items-center justify-between">
          <h1 className="text-2xl font-bold text-r1z3-dark">r!z3</h1>
          
          <nav className="flex gap-6">
            <button onClick={() => onTabChange('leaderboard')} className={tabClass('leaderboard')}>
              Leaderboard
            </button>
            <button onClick={() => onTabChange('profile')} className={tabClass('profile')}>
              Profile
            </button>
          </nav>

          {userId ? (
            <button
              onClick={() => {
                localStorage.removeItem('r1z3_user_id');
                window.location.reload();
              }}
              className="px-4 py-2 bg-r1z3-lavender text-r1z3-dark rounded-lg hover:bg-r1z3-matcha transition-colors"
            >
              Logout
            </button>
          ) : (
            <button
              onClick={() => {
                const id = prompt('Enter your Discord User ID:');
                if (id) onLogin(id);
              }}
              className="px-4 py-2 bg-r1z3-peach text-r1z3-dark rounded-lg hover:bg-r1z3-matcha transition-colors"
            >
              Discord Login
            </button>
          )}
        </div>
      </div>
    </header>
  );
}
