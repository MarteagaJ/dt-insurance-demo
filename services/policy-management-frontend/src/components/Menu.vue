<template>
  <sui-menu>
    <router-link is="sui-menu-item" icon="file outline" to="/" :active="activeLink === '/'">Policies</router-link>
    <router-link
      is="sui-menu-item"
      icon="handshake outline"
      to="/insurance-quote-requests"
      :active="activeLink === '/insurance-quote-requests'"
    >Insurance Quote Requests</router-link>
    <router-link
      is="sui-menu-item"
      icon="user circle outline"
      to="/customers"
      :active="activeLink === '/customers'"
    >Customers</router-link>
    <div class="right menu">
      <!-- Dynatrace RUM captures data-user-email as an event property for the session's user.identifier
           (deploy/dynatrace/rum/README.md). -->
      <template v-if="staff">
        <div
          id="lm-signed-in-user"
          class="item"
          :data-user-email="staff.email"
          data-testid="signed-in-user"
          :title="staff.email"
        ><i class="user icon"></i>{{ staff.name }}</div>
        <a class="item" title="Sign out" aria-label="Sign out" data-testid="staff-signout" @click="signOut">
          <i class="sign out icon"></i>
        </a>
      </template>
      <router-link v-else class="item" to="/signin" data-testid="nav-signin">
        <i class="sign in icon"></i>Sign in
      </router-link>
    </div>
  </sui-menu>
</template>

<script>
import { getStaffUser, clearStaffUser } from '@/staff'

export default {
  name: 'Menu',
  data() {
    return {
      activeLink: this.$route.path,
      staff: getStaffUser()
    }
  },
  watch: {
    $route(to, from) {
      this.activeLink = to.path
      this.staff = getStaffUser()
    }
  },
  methods: {
    signOut() {
      clearStaffUser()
      this.staff = null
      if (this.$route.path !== '/signin') {
        this.$router.push('/signin')
      }
    }
  }
}
</script>

<style scoped>
</style>
