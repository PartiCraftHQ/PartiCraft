import { defineMessages } from '../i18n';

export const projectMessages = defineMessages({
  includeResults: { id: 'mpm.archive.includeResults', defaultMessage: 'Include results' },
  resultsHint: {
    id: 'mpm.archive.resultsHint',
    defaultMessage:
      'Include 3D results for replay without recomputing. Leave unchecked for a smaller file with just the model and chats.',
  },
  export: { id: 'mpm.archive.export', defaultMessage: 'Export' },
  temporaryChats: { id: 'mpm.temporaryChats', defaultMessage: 'Temporary chats' },
  projects: { id: 'mpm.projects', defaultMessage: 'Projects' },
  create: { id: 'mpm.project.create', defaultMessage: 'New project' },
  open: { id: 'mpm.project.open', defaultMessage: 'Open project' },
  invalidName: { id: 'mpm.project.invalidName', defaultMessage: 'Enter a valid project name.' },
  name: { id: 'mpm.project.name', defaultMessage: 'Project name' },
  path: { id: 'mpm.project.path', defaultMessage: 'Working directory' },
  browse: { id: 'mpm.project.browse', defaultMessage: 'Choose folder' },
  cancel: { id: 'mpm.project.cancel', defaultMessage: 'Cancel' },
  empty: { id: 'mpm.project.empty', defaultMessage: 'No conversations yet' },
  newChat: { id: 'mpm.project.newChat', defaultMessage: 'New conversation in this project' },
  archiveLabel: {
    id: 'mpm.project.archiveDescription',
    defaultMessage: 'Single-file project package (.pac)',
  },
  archiveHint: {
    id: 'mpm.project.archiveHint',
    defaultMessage:
      'Bundle geometry, cases and chats in one .pac file to open on another device. Uncheck to save as a folder.',
  },
});
