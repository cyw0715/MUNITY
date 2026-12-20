import api from '../api'

export async function exportFile(url, filename, params) {
  const { data } = await api.get(url, { responseType:'blob', timeout:120000, params })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(data)
  link.download = filename
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 30000)
}
