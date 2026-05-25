/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    screens: {
      'xs': '400px',
      'sm': '640px',
      'md': '768px',
      'lg': '1024px',
      'xl': '1280px',
      '2xl': '1536px',
    },
    extend: {
      colors: {
        'bg-primary': '#1C1C1C',
        'accent-purple': 'rgba(140, 69, 255, 0.5)',
        'profit-bg': 'rgba(192, 255, 141, 0.4)',
        'loss-bg': 'rgba(255, 141, 141, 0.4)',
        'border-gray': '#ADADAD',
      },
      fontFamily: {
        'pragmatica': ['Pragmatica', 'sans-serif'],
        'despair': ['Despair Display', 'sans-serif'],
      },
    },
  },
  plugins: [],
}

