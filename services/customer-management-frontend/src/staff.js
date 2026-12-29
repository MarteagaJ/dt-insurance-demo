// @flow
//
// Demo staff sign-in for the agent console. There is no real authentication: the agent picks a name from this
// roster and the choice is kept in localStorage, so a returning browser stays signed in. The signed-in agent is
// shown in the menu bar (#lm-signed-in-user), where Dynatrace RUM captures it for the session's user identifier.
// Keep this roster in sync with AGENTS in load-generator/*/demo_users.py.

export type StaffUser = { email: string, name: string }

export const STAFF: Array<StaffUser> = [
  { name: "Hannah Keller", email: "hannah.keller@lakeside-mutual.example.com" },
  { name: "Marco Bianchi", email: "marco.bianchi@lakeside-mutual.example.com" },
  { name: "Priya Raman", email: "priya.raman@lakeside-mutual.example.com" },
  { name: "Jonas Weber", email: "jonas.weber@lakeside-mutual.example.com" },
  { name: "Grace Okafor", email: "grace.okafor@lakeside-mutual.example.com" },
  { name: "Luis Ortega", email: "luis.ortega@lakeside-mutual.example.com" },
  { name: "Emma Lindqvist", email: "emma.lindqvist@lakeside-mutual.example.com" },
  { name: "Daniel Novak", email: "daniel.novak@lakeside-mutual.example.com" },
]

const STORAGE_KEY = "lakeside.staffUser"

export function getStaffUser(): ?StaffUser {
  try {
    const email = window.localStorage.getItem(STORAGE_KEY)
    return STAFF.find(s => s.email === email) || null
  } catch (e) {
    return null
  }
}

export function setStaffUser(email: string) {
  try {
    window.localStorage.setItem(STORAGE_KEY, email)
  } catch (e) {
    // storage disabled: the agent simply stays signed out
  }
}

export function clearStaffUser() {
  try {
    window.localStorage.removeItem(STORAGE_KEY)
  } catch (e) {
    // ignore
  }
}
