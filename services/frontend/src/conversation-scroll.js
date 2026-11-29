export function isFollowingConversation (element) {
  return !element || element.scrollHeight - element.scrollTop - element.clientHeight < 100
}

// Anchor to a keyed message, not the total height (live answers may change below it).
export function captureReadingPosition (element) {
  if (!element) return () => {}
  const top = element.getBoundingClientRect().top
  const anchor = [...element.querySelectorAll('[id^="message-"]')]
    .find(message => message.getBoundingClientRect().bottom > top)
  if (!anchor) return () => {}
  const offset = anchor.getBoundingClientRect().top - top
  return () => {
    if (!element.contains(anchor)) return
    element.scrollTop += anchor.getBoundingClientRect().top - element.getBoundingClientRect().top - offset
  }
}
