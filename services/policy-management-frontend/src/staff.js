// Demo staff sign-in for the underwriting console. There is no real authentication: the underwriter picks a name
// from this roster and the choice is kept in localStorage, so a returning browser stays signed in. The signed-in
// underwriter is shown in the menu (#lm-signed-in-user), where Dynatrace RUM captures it for the session's user
// identifier. Keep this roster in sync with UNDERWRITERS in load-generator/*/demo_users.py.

export const STAFF = [
  { name: 'Sofia Brandt', email: 'sofia.brandt@lakeside-mutual.example.com' },
  { name: 'Kenji Watanabe', email: 'kenji.watanabe@lakeside-mutual.example.com' },
  { name: 'Olivia Martin', email: 'olivia.martin@lakeside-mutual.example.com' },
  { name: 'Aaron Fischer', email: 'aaron.fischer@lakeside-mutual.example.com' },
  { name: 'Nadia Haddad', email: 'nadia.haddad@lakeside-mutual.example.com' }
]

const STORAGE_KEY = 'lakeside.staffUser'

export function getStaffUser() {
  try {
    const email = window.localStorage.getItem(STORAGE_KEY)
    return STAFF.find(s => s.email === email) || null
  } catch (e) {
    return null
  }
}

export function setStaffUser(email) {
  try {
    window.localStorage.setItem(STORAGE_KEY, email)
  } catch (e) {
    // storage disabled: the underwriter simply stays signed out
  }
}

export function clearStaffUser() {
  try {
    window.localStorage.removeItem(STORAGE_KEY)
  } catch (e) {
    // ignore
  }
}
