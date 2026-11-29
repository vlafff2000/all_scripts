import { createRoot } from 'react-dom/client'
import '../../../pxg_core/web-ui/desktopDownload'
import { loadGroupColorOverrides } from '../../../pxg_core/web-ui/groupColors'
import '@fontsource/pt-sans/cyrillic-400.css'
import '@fontsource/pt-sans/cyrillic-700.css'
import '@fontsource/pt-sans/latin-400.css'
import '@fontsource/pt-sans/latin-700.css'
import './prefs'
import App from './App'
import { DetachedAdaptTable } from './AdaptTableWindow'
import '../../../pxg_core/web-ui/base.css'
import '../../../pxg_core/web-ui/resources.css'
import '../../../pxg_core/web-ui/filepicker.css'
import '../../../pxg_core/web-ui/logbutton.css'
import { mountLogButton } from '../../../pxg_core/web-ui/LogButton'
import '../../../pxg_core/web-ui/busybar.css'
import { mountBusyBar } from '../../../pxg_core/web-ui/BusyBar'
import '../../../pxg_core/web-ui/chart/chart-shell.css'
import '../../../pxg_core/web-ui/table/table.css'
import '../../../pxg_core/web-ui/datagrid.css'
import './styles.css'
import './app.css'

const tableId = /^#\/adapt-table\/([a-f0-9]{32})$/.exec(location.hash)?.[1]
createRoot(document.getElementById('root')!).render(tableId ? <DetachedAdaptTable id={tableId} /> : <App />)
if (!tableId) {
  mountLogButton()
  void loadGroupColorOverrides()
  mountBusyBar()
}
