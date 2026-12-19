/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        brand: {
          50: '#EEF2FF',
          100: '#E0E7FF',
          400: '#6366F1',
          500: '#4F46E5',
          600: '#4338CA',
          700: '#3730A3',
        },
        dark: {
          bg: '#090A0F',
          surface: '#0E1016',
          card: '#12151D',
          cardHover: '#181B25',
          border: 'rgba(255, 255, 255, 0.08)',
          borderLight: 'rgba(255, 255, 255, 0.14)',
          text: '#FAFAFA',
          muted: '#9CA3AF',
          input: '#161922',
        },
        light: {
          bg: '#F8F9FB',
          card: '#FFFFFF',
          border: '#E4E4E7',
          text: '#09090B',
          muted: '#71717A',
        },
        success: '#10B981',
        danger: '#EF4444',
        warning: '#F59E0B',
      },
      fontFamily: {
        sans: ['Inter', '-apple-system', 'BlinkMacSystemFont', 'sans-serif'],
      },
      boxShadow: {
        'tailadmin': '0px 8px 20px -4px rgba(0, 0, 0, 0.12)',
        'tailadmin-card': '0px 1px 2px 0px rgba(0, 0, 0, 0.04)',
        'tailadmin-dark': '0px 4px 20px -2px rgba(0, 0, 0, 0.4)',
      }
    },
  },
  plugins: [],
}
