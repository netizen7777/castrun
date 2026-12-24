import {mountMonitorApp} from './app.ts';
import {createMcpBridge} from './bridge-mcp.ts';

void mountMonitorApp(createMcpBridge());
