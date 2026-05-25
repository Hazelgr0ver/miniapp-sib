import { cn } from '../../utils/cn'

export const Table = ({ children, className }) => {
  return (
    <div className="overflow-x-auto">
      <table className={cn('w-full border-collapse', className)}>
        {children}
      </table>
    </div>
  )
}

export const TableHeader = ({ children, className }) => {
  return (
    <thead className={cn('bg-gray-800', className)}>
      {children}
    </thead>
  )
}

export const TableRow = ({ children, className, isProfit, isLoss }) => {
  return (
    <tr
      className={cn(
        'border-b-2 border-border-gray',
        isProfit && 'bg-profit-bg',
        isLoss && 'bg-loss-bg',
        className
      )}
    >
      {children}
    </tr>
  )
}

export const TableHead = ({ children, className }) => {
  return (
    <th className={cn('px-4 py-3 text-left text-sm font-semibold text-gray-300 border-r-2 border-border-gray last:border-r-0', className)}>
      {children}
    </th>
  )
}

export const TableCell = ({ children, className }) => {
  return (
    <td className={cn('px-4 py-3 text-sm text-white border-r-2 border-border-gray last:border-r-0', className)}>
      {children}
    </td>
  )
}

