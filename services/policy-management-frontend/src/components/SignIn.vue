<template>
  <div>
    <h3 class="ui header">Sign in to the underwriting console</h3>
    <form class="ui form" @submit.prevent="signIn">
      <div class="field">
        <label for="staff-select">Underwriter</label>
        <select id="staff-select" name="staff" data-testid="staff-select" v-model="email">
          <option v-for="s in staff" :key="s.email" :value="s.email">{{ s.name }} ({{ s.email }})</option>
        </select>
      </div>
      <button class="ui primary button" type="submit" data-testid="staff-signin">Sign in</button>
    </form>
  </div>
</template>

<script>
// Demo sign-in: pick an underwriter from the roster (no password). See ../staff.js.
import { STAFF, getStaffUser, setStaffUser } from '@/staff'

export default {
  name: 'SignIn',
  data() {
    return {
      staff: STAFF,
      email: (getStaffUser() || STAFF[0]).email
    }
  },
  methods: {
    signIn() {
      setStaffUser(this.email)
      this.$router.push('/')
    }
  }
}
</script>
