import { cn } from '../../utils/cn'

export const Button = ({ children, className, variant = 'primary', ...props }) => {
  return (
    <button
      className={cn(
        'px-4 py-2 rounded-lg font-medium transition-colors',
        variant === 'primary' && 'bg-accent-purple hover:bg-purple-600 text-white',
        variant === 'secondary' && 'bg-gray-800 hover:bg-gray-700 text-white border-2 border-border-gray',
        className
      )}
      {...props}
    >
      {children}
    </button>
  )
}

