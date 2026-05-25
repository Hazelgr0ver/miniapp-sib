import { cn } from '../../utils/cn'

export const Input = ({ className, ...props }) => {
  return (
    <input
      className={cn(
        'w-full px-4 py-2 bg-gray-800 border-2 border-border-gray rounded-lg text-white placeholder-gray-500 focus:outline-none focus:border-accent-purple',
        className
      )}
      {...props}
    />
  )
}

export const Select = ({ className, children, ...props }) => {
  return (
    <select
      className={cn(
        'w-full px-4 py-2 bg-gray-800 border-2 border-border-gray rounded-lg text-white focus:outline-none focus:border-accent-purple',
        className
      )}
      {...props}
    >
      {children}
    </select>
  )
}

