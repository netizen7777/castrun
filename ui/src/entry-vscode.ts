import {mountMonitorApp} from './app.ts';
import {createVsCodeBridge} from './bridge-vscode.ts';

void mountMonitorApp(createVsCodeBridge());
