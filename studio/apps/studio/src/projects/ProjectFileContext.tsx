import { createContext } from 'react';

// Bind links to the message's conversation, including mounted background chats.
export const ProjectFileSessionContext = createContext<string | null>(null);

// Background conversations remain mounted; their portals must not stay in front.
export const ProjectFileSessionVisibleContext = createContext(true);
